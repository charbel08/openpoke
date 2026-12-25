"""Send generated panels through OpenPoke's interaction loop and the paid runner."""

from __future__ import annotations

import json
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from evals.overload import runner
from server.agents.interaction_agent import agent
from server.config import get_settings
from server.services.conversation import get_conversation_log, get_working_memory_log
from server.services.execution import get_agent_roster, get_execution_agent_logs


@contextmanager
def _world(names: list[str]):
    """Isolate writes per try. No worker runs, so only the roster needs seeding."""
    roster = get_agent_roster()
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        path = folder / "roster.json"
        path.write_text(json.dumps(names))
        with (
            patch.object(roster, "_roster_path", path),
            patch.object(roster, "_agents", []),
            patch.object(get_execution_agent_logs(), "_base_dir", folder),
            patch.object(get_conversation_log(), "_path", folder / "chat.txt"),
            patch.object(get_working_memory_log(), "_path", folder / "memory.txt"),
        ):
            roster.load()
            yield


@contextmanager
def _panel(visible: list[str], body: str):
    """Only render the chosen names. The dispatch tool can still resolve hidden workers."""
    render = agent._render_active_agents

    def render_panel():
        with patch.object(get_agent_roster(), "get_agents", return_value=visible):
            rendered = render()
            # Only the controlled padding arms add non-candidate text.
            if body != rendered:
                entries = [line for line in body.splitlines() if line.startswith('<agent name="')]
                if "\n".join(entries) != rendered:
                    raise ValueError("Roster rendering differs from the prepared panel")
            return body

    with patch.object(agent, "_render_active_agents", render_panel):
        yield


def _key(task: dict) -> tuple[str, str, int]:
    return task["message"], task["listed"], task["try"]


def _play(task: dict, allowance: Decimal, bound: Decimal) -> dict:
    # Construct the world in the child instead of sending thousands of workers through the pool.
    from . import experiment, recorded

    runner._Meter.reset(allowance, bound)
    source = recorded if task.get("pr1") else experiment
    metadata, world, visible, body = source.prepare(task, timed=True)
    if _key(metadata) != _key(task):
        raise ValueError("prepared trial changed its resume key")
    names = [w.name for w in world.workers]
    if len(set(visible)) != len(visible) or not set(visible).issubset(names):
        raise ValueError("a panel must contain distinct workers from the world")
    with _world(names):
        row = runner.route(world.query, world.conversation, world.at, _panel(visible, body))

    # The actual prompt is authoritative. Preserve any costs even if a renderer change broke a panel.
    shown = row.pop("shown", [])
    if shown != visible and "error" not in row:
        row.pop("gave_to", None)
        row["error"] = "rendered roster differs from the requested panel"
    return {**metadata, **row, "visible": len(shown),
            "hit": int(not set(world.right).isdisjoint(shown)) if world.right else None}


def execute(path: Path, tasks: list[dict], version: str, model: str, cap: float,
            max_call_cost: float, jobs: int) -> str:
    """Append paid attempts to path, with the runner's budget, retry and resume rules."""
    indexed = {_key(task): task for task in tasks}
    if len(indexed) != len(tasks):
        raise ValueError("duplicate (message, listed, try) in the run plan")
    if jobs < 1:
        raise ValueError("jobs must be positive")
    if not get_settings().openrouter_api_key:
        raise SystemExit("OPENROUTER_API_KEY is not set in .env, so nothing was started.")

    stop = multiprocessing.Event()
    with ProcessPoolExecutor(jobs, initializer=runner.configure, initargs=(model, stop)) as pool:
        return runner.run(pool, jobs, list(indexed), cap, path, version, max_call_cost,
                          job=lambda key: partial(_play, indexed[key]))
