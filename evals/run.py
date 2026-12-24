"""Paid score: sends each saved message to Poke and records which worker it chooses.

    python -m evals.run shortlist --cap 2                       all 151 workers
    python -m evals.run shortlist --cap 5 --sizes 10 50 all     every list size

Answers go to evals/results/shortlist.jsonl. Running it again continues where it stopped.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
from concurrent.futures import FIRST_COMPLETED, Executor, ProcessPoolExecutor, wait
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from types import SimpleNamespace
from typing import Any, Dict, List

import httpx

import server
from evals.cases import SIZES, TRIES, SavedChat
from evals.score import RESULTS, Try, read_answers, report
from server.agents.interaction_agent import tools
from server.agents.interaction_agent.runtime import InteractionAgentRuntime
from server.config import get_settings
from server.logging_config import logger

MODEL = "anthropic/claude-haiku-5.5"  # the saved answers came from it; OpenPoke's default is no longer on OpenRouter
AT_ONCE = 8
FAILURES_ALLOWED = 10


# -- One try. Each runs in a process of its own, because OpenPoke keeps one list of workers per process. --


class _Meter:
    """What the current try has spent, and what it may spend."""

    cost, allowance, calls = 0.0, 0.0, 0


class _MeteredClient(httpx.AsyncClient):
    """OpenPoke makes every AI call through this client, so no part of it can spend unseen."""

    async def post(self, *args: Any, **kwargs: Any) -> httpx.Response:
        if _Meter.cost > _Meter.allowance:
            raise RuntimeError("this try reached its spending limit")
        _Meter.calls += 1
        response = await super().post(*args, **kwargs)
        if response.is_success:
            body = response.json()
            cost = (body.get("usage") or {}).get("cost")
            if cost is None:
                raise RuntimeError(f"no cost was given, so the cap can't be kept: {str(body)[:200]}")
            _Meter.cost += cost
            if body["choices"][0].get("finish_reason") == "error":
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
        self.conversation, self.turns = conversation, 0
        self.workers = tools._EXECUTION_BATCH_MANAGER = _Workers()

    def _load_conversation_transcript(self) -> str:
        return self.conversation

    async def _make_llm_call(self, system_prompt: str, messages: List[Dict[str, Any]]) -> Dict[str, Any]:
        await _finish_background_work()
        if self.workers.given:
            return {"choices": [{"message": {"content": ""}}]}
        self.turns += 1
        return await super()._make_llm_call(system_prompt, messages)


async def _finish_background_work() -> None:
    """OpenPoke hands work over in the background, so this waits for it to arrive."""

    await asyncio.gather(*(asyncio.all_tasks() - {asyncio.current_task()}))


def start(folder: str, model: str) -> None:
    """Prepare this process: files in a temporary folder, one AI model, and no real workers or summaries."""

    global _chat
    _chat = SavedChat(Path(mkdtemp(dir=folder)))
    httpx.AsyncClient = _MeteredClient
    logger.setLevel(logging.CRITICAL)  # failures are in the results, and the rest is a line per step
    settings = get_settings()
    settings.conversation_summary_threshold = 0  # Poke's replies would set off paid summaries
    for name in type(settings).model_fields:
        if name.endswith("_model"):
            setattr(settings, name, model)


def play(message_id: str, size: Any, attempt: int, allowance: float) -> Dict[str, Any]:
    message = next(m for m in _chat.messages if m.id == message_id)
    _chat.set_up(message, size, attempt)
    _Meter.cost, _Meter.allowance, _Meter.calls = 0.0, allowance, 0

    async def answer() -> Any:
        poke = _Poke(message.conversation)
        result = await poke.execute(message.text)
        await _finish_background_work()
        return poke, result

    poke, result = asyncio.run(answer())
    row = {"message": message_id, "listed": size, "try": attempt, "calls": _Meter.calls, "cost": _Meter.cost}
    given = poke.workers.given
    if result.success or given or poke.turns == poke.MAX_TOOL_ITERATIONS:
        names, instructions = [g["name"] for g in given], [g["instructions"] for g in given]
        return {**row, "gave_to": names, "instructions": instructions, "reply": result.response}
    return {**row, "error": result.error}  # not Poke's choice, so it is never marked


# -- A whole run --


def plan(chat: SavedChat, sizes: List[Any]) -> List[Try]:
    """The tries the saved answers have. A full round comes before the next, so a run cut short is still balanced."""

    return [(m.id, size, attempt) for attempt in TRIES for size in sizes
            for m in chat.messages if m.right or attempt == 1]


def run(pool: Executor, at_once: int, todo: List[Try], cap: float, path: Path, version: str) -> str:
    """Answer every try that isn't in the file yet. Returns why it ended."""

    rows = read_answers(path)
    if any(r["version"] != version for r in rows):
        raise SystemExit(f"{path.name} was made with other code or another model. Choose a new name.")
    done = {(r["message"], r["listed"], r["try"]) for r in rows if "error" not in r}
    waiting, running, failures = [t for t in todo if t not in done], {}, 0
    path.parent.mkdir(parents=True, exist_ok=True)

    while waiting or running:
        spent = sum(r["cost"] for r in rows)
        dearest = max((r["cost"] / r["calls"] for r in rows if r["cost"]), default=0.0)
        # The first try runs alone and shows the price. After that, each try keeps enough aside for its longest
        # possible answer, so tries running side by side can't pass the cap together.
        allowance = InteractionAgentRuntime.MAX_TOOL_ITERATIONS * dearest or cap - spent
        room = at_once if dearest else 1
        stop = failures > (FAILURES_ALLOWED if dearest else 0) or spent >= cap
        while waiting and not stop and len(running) < room and spent + sum(running.values()) + allowance <= cap:
            running[pool.submit(play, *waiting.pop(0), allowance)] = allowance
        if not running:
            return f"Stopped early. Spent: ${spent:.2f} of ${cap:.2f}. Failed tries: {failures}."
        for finished in wait(running, return_when=FIRST_COMPLETED).done:
            del running[finished]
            row = {**finished.result(), "version": version}
            rows.append(row)
            with path.open("a") as file:
                file.write(json.dumps(row, ensure_ascii=False) + "\n")
            if "error" in row:
                failures += 1
                print(f"{row['message']} with {row['listed']} workers failed: {row['error']}")
    return f"Finished. Failed tries: {failures}. Run it again to retry them." if failures else "Finished."


def version_of(model: str) -> str:
    """Changes with OpenPoke's code or the model, so answers from two versions never end up in one file."""

    root = Path(server.__file__).parent
    files = [f for f in sorted([*root.rglob("*.py"), *root.rglob("*.md")]) if "venv" not in f.parts]
    return hashlib.sha256(b"\0".join([model.encode(), *(f.read_bytes() for f in files)])).hexdigest()[:12]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("name", help="a name for this version of OpenPoke")
    parser.add_argument("--cap", type=float, required=True, help="the most this file's answers may cost, in dollars")
    parser.add_argument("--sizes", nargs="+", choices=[str(s) for s in SIZES], default=["all"],
                        help="how many workers exist")
    parser.add_argument("--model", default=MODEL)
    args = parser.parse_args()
    if not get_settings().openrouter_api_key:
        raise SystemExit("OPENROUTER_API_KEY is not set in .env, so nothing was started.")

    with TemporaryDirectory() as folder:
        chat = SavedChat(Path(folder))
        todo = plan(chat, [s for s in SIZES if str(s) in args.sizes])
        print(f"{len(todo)} answers from {args.model}, for ${args.cap:.2f} at most")
        with ProcessPoolExecutor(AT_ONCE, initializer=start, initargs=(folder, args.model)) as pool:
            print(run(pool, AT_ONCE, todo, args.cap, RESULTS / f"{args.name}.jsonl", version_of(args.model)))
        print("\n" + report(chat, args.name))


if __name__ == "__main__":
    main()
