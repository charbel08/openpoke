"""Runs OpenPoke's own interaction loop with a spending cap. Workers are stubs, so no task is carried out.

The budget assumes the provider charges at most the given bound per request.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
from concurrent.futures import FIRST_COMPLETED, Executor, wait
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from decimal import Decimal
from html import unescape
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx

import server
from server.agents.interaction_agent import tools
from server.agents.interaction_agent.runtime import InteractionAgentRuntime
from server.config import get_settings
from server.logging_config import logger
from server.utils import timezones

FAILURES_ALLOWED = 10

Try = Tuple[str, str, int]  # case, conditions, attempt


# -- One try. Each runs in a process of its own, because OpenPoke keeps one list of workers per process. --


class _Meter:
    """One try per process. Reserve for concurrent requests before yielding to the event loop."""

    stop_event: Any = None

    @classmethod
    def reset(cls, allowance: Decimal, bound: Decimal) -> None:
        cls.allowance, cls.bound = allowance, bound
        cls.cost = cls.unknown = cls.reserved = Decimal(0)
        cls.calls = 0
        cls.prompt_tokens: Optional[int] = 0
        cls.over_bound = Decimal(0)

    @classmethod
    def stop(cls) -> None:
        if cls.stop_event is not None:
            cls.stop_event.set()


class _MeteredClient(httpx.AsyncClient):
    """OpenPoke makes every AI call through this client, so no part of it can spend unseen."""

    async def post(self, *args: Any, **kwargs: Any) -> httpx.Response:
        if _Meter.stop_event is not None and _Meter.stop_event.is_set():
            raise RuntimeError("another request stopped the run")
        if _Meter.cost + _Meter.unknown + _Meter.reserved + _Meter.bound > _Meter.allowance:
            raise RuntimeError("this try reached its spending limit")
        _Meter.reserved += _Meter.bound
        _Meter.calls += 1
        try:
            response = await super().post(*args, **kwargs)
            body = response.json()
            usage = body.get("usage") or {}
            if usage.get("cost") is None:
                raise ValueError("provider did not report a charge")
            cost = Decimal(str(usage["cost"]))
            if not cost.is_finite() or cost < 0:
                raise ValueError("invalid charge")
        except Exception:
            # Even a timed-out request may have been billed, so it uses up the most it could have cost.
            _Meter.unknown += _Meter.bound
            raise
        finally:
            _Meter.reserved -= _Meter.bound
        _Meter.cost += cost
        tokens = usage.get("prompt_tokens")
        if _Meter.prompt_tokens is not None:
            _Meter.prompt_tokens = _Meter.prompt_tokens + tokens if isinstance(tokens, int) else None
        if cost > _Meter.bound:
            _Meter.over_bound = max(_Meter.over_bound, cost)
            _Meter.stop()
            raise RuntimeError(f"provider charged ${cost} above the per-call bound of ${_Meter.bound}")
        if response.is_success and body["choices"][0].get("finish_reason") == "error":
            raise RuntimeError("the AI stopped with an error")
        return response


class _Workers:
    """Takes the work Poke hands over. Nothing is carried out."""

    def __init__(self) -> None:
        self.given: List[Dict[str, str]] = []

    async def execute_agent(self, agent_name: str, instructions: str) -> Any:
        self.given.append({"name": agent_name, "instructions": instructions})
        return SimpleNamespace(success=True)


class _Poke(InteractionAgentRuntime):
    """OpenPoke's own Poke, given a saved conversation and stopped once it has handed over the work."""

    def __init__(self, conversation: str) -> None:
        super().__init__()
        self.conversation = conversation
        self.roster = {}
        self.workers = tools._EXECUTION_BATCH_MANAGER = _Workers()

    def _load_conversation_transcript(self) -> str:
        return self.conversation

    async def _make_llm_call(self, system_prompt: str, messages: List[Dict[str, Any]]) -> Dict[str, Any]:
        await _finish_background_work()
        if self.workers.given:
            return {"choices": [{"message": {"content": ""}}]}
        if not self.roster:
            self.roster = roster_stats(messages[0]["content"])
        return await super()._make_llm_call(system_prompt, messages)


async def _finish_background_work() -> None:
    """OpenPoke hands work over in the background, so this waits for it to arrive."""

    await asyncio.gather(*(asyncio.all_tasks() - {asyncio.current_task()}))


def roster_stats(page: str) -> dict:
    """Count only the roster, even if another part of the prompt mentions agent names."""

    body = page.split("</conversation_history>", 1)[1]
    roster = body.split("<active_agents>", 1)[1].split("</active_agents>", 1)[0]
    return {"shown": [unescape(name) for name in re.findall(r'<agent name="([^"]*)"', roster)],
            "roster_chars": len(roster.strip()), "roster_lexical_tokens": len(re.findall(r"\w+|[^\w\s]", roster))}


@contextmanager
def clock(moment: str):
    """Freeze OpenPoke's user clock. Network timeouts and elapsed time still use real time."""

    instant = datetime.fromisoformat(moment).replace(tzinfo=ZoneInfo("America/New_York"))

    class ReplayTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    with patch.object(timezones, "datetime", ReplayTime), \
         patch.object(timezones, "resolve_user_timezone", return_value=instant.tzinfo):
        yield


def configure(model: str, stop_event: Any) -> None:
    """Prepare this process: one AI model, metered calls, and no paid summaries."""

    _Meter.stop_event = stop_event
    httpx.AsyncClient = _MeteredClient
    logger.setLevel(logging.CRITICAL)  # failures are in the results, and the rest is a line per step
    settings = get_settings()
    settings.conversation_summary_threshold = 0  # Poke's replies would set off paid summaries
    for name in type(settings).model_fields:
        if name.endswith("_model"):
            setattr(settings, name, model)


def route(text: str, conversation: str, moment: str, panel: AbstractContextManager) -> Dict[str, Any]:
    """Run the interaction loop after the caller has reset the meter and installed the full roster."""

    async def answer() -> Any:
        poke = _Poke(conversation)
        result = await poke.execute(text)
        await _finish_background_work()
        return poke, result

    with clock(moment):
        started = perf_counter()
        with panel:
            poke, result = asyncio.run(answer())
        elapsed = perf_counter() - started
    row = {"calls": _Meter.calls, **poke.roster, "model": poke.model,
           "cost": float(_Meter.cost), "prompt_tokens": _Meter.prompt_tokens, "latency_ms": round(1000 * elapsed, 2)}
    if _Meter.unknown:
        row.update(error=f"unknown provider charge: {result.error}", unknown_cost=float(_Meter.unknown))
    if _Meter.over_bound:
        row.update(error=result.error, bound_exceeded=float(_Meter.over_bound))
    if "error" in row:
        return row
    given = poke.workers.given
    if result.success or result.error == "Reached tool iteration limit without final response":
        names, instructions = [g["name"] for g in given], [g["instructions"] for g in given]
        return {**row, "gave_to": names, "instructions": instructions, "reply": result.response}
    return {**row, "error": result.error}  # not Poke's choice, so it is never marked


# -- A whole run --


def read_answers(path: Path) -> List[Dict[str, Any]]:
    """Every line of a results file, including calls that failed: those have an `error` and no `gave_to`."""

    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _charge(row: Dict[str, Any]) -> Decimal:
    """What a try cost, plus the most that any call without a reported charge could have cost."""

    return Decimal(str(row["cost"])) + Decimal(str(row.get("unknown_cost", 0)))


def run(pool: Executor, at_once: int, todo: List[Try], cap: float, path: Path, version: str,
        max_call_cost: float, job: Callable[[Try], Callable]) -> str:
    """Reserve a disjoint allowance for each worker, then settle its actual charges, including retries."""

    if not all(math.isfinite(value) and value > 0 for value in (cap, max_call_cost)):
        raise SystemExit("Both --cap and --max-call-cost must be finite positive dollar amounts.")
    budget, bound = Decimal(str(cap)), Decimal(str(max_call_cost))
    path.parent.mkdir(parents=True, exist_ok=True)

    # Don't automatically retry after a process crash or a Ctrl-C. The provider may already have billed
    # a request whose cost never made it to the results file. Also prevent two writers sharing one cap.
    pending = path.with_suffix(".pending")
    try:
        pending.touch(exist_ok=False)
    except FileExistsError:
        raise SystemExit(f"{path.name} has an active or interrupted run. Check charges before clearing {pending}.")
    rows = read_answers(path)
    if any(r["version"] != version for r in rows):
        pending.unlink()
        raise SystemExit(f"{path.name} was made with other code, data or settings. Choose a new name.")

    done = {(r["message"], r["listed"], r["try"]) for r in rows if "error" not in r}
    waiting = [t for t in todo if t not in done]
    spent = sum(map(_charge, rows), Decimal(0))
    dearest = max((Decimal(str(r.get("bound_exceeded", 0))) for r in rows), default=Decimal(0))
    running, failures = {}, 0
    with path.open("a") as file:
        while waiting or running:
            # Probe with one try first. At the end of the budget, a partial allowance can still pay for
            # a short turn. The meter refuses a new call unless the entire bound remains available.
            room = at_once if done else 1
            while (waiting and dearest <= bound and failures <= (FAILURES_ALLOWED if done else 0)
                   and len(running) < room):
                available = budget - spent - sum(running.values())
                if available < bound:
                    break
                allowance = min(available, InteractionAgentRuntime.MAX_TOOL_ITERATIONS * bound)
                key = waiting.pop(0)
                running[pool.submit(job(key), allowance, bound)] = allowance
            if not running:
                break
            for finished in wait(running, return_when=FIRST_COMPLETED).done:
                allowance = running.pop(finished)
                row = {**finished.result(), "version": version}
                spent += _charge(row)
                dearest = max(dearest, Decimal(str(row.get("bound_exceeded", 0))))
                file.write(json.dumps(row, ensure_ascii=False) + "\n")
                file.flush()
                if "error" in row:
                    failures += 1
                    print(f"{row['message']} at {row['listed']} failed: {row['error']}")
                else:
                    done.add((row["message"], row["listed"], row["try"]))
    pending.unlink()
    if dearest > bound:
        return f"Stopped. One call cost ${dearest}. Run it again with a higher --max-call-cost to continue."
    if waiting or failures:
        return f"Stopped early. Spent: ${spent} of ${budget}. Failed tries: {failures}. Run it again to continue."
    return "Finished."


def version_of(model: str, **config: Any) -> str:
    """Include the server code and the nonsecret run configuration. Budget changes allow resumption."""

    root = Path(server.__file__).parent
    digest = hashlib.sha256(json.dumps([model, config], sort_keys=True).encode())
    for source in sorted([*root.rglob("*.py"), *root.rglob("*.md")]):
        if source.is_file() and "venv" not in source.parts:
            digest.update(source.relative_to(root.parent).as_posix().encode())
            digest.update(hashlib.sha256(source.read_bytes()).digest())
    return digest.hexdigest()[:16]
