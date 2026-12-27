"""Runs OpenPoke's own front agent, Poke, unchanged. Its workers are stand-ins, so no email is sent."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from functools import cache
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx

from evals.overload import jobs
from evals.overload.models import (
    ANTHROPIC,
    HAIKU,
    TERMINAL_STOPS,
    VERSION,
    ChargeExceeded,
    Client,
    Line,
    ModelStop,
    OverBudget,
)
from evals.overload.padding import render
from server.agents.interaction_agent import agent, tools
from server.agents.interaction_agent.runtime import UNRESOLVED_HANDOFF, InteractionAgentRuntime
from server.config import get_settings
from server.logging_config import logger
from server.services.conversation import get_conversation_log, get_working_memory_log
from server.services.conversation.summarization import scheduler
from server.services.execution import get_agent_roster, get_execution_agent_logs, matter_cards, shortlist
from server.utils import timezones

ZONE = ZoneInfo("Europe/London")
CHAT_TRIES = 3  # for one request in a played chat, so that one failure doesn't lose the whole chat
SUMMARY_EVERY = get_settings().conversation_summary_threshold  # OpenPoke's own setting


def use(model: str) -> None:
    """Prepare this process: one model for everything, and every request through our own connection."""
    httpx.AsyncClient = Client
    logger.setLevel(logging.CRITICAL)
    settings = get_settings()
    settings.openrouter_api_key = "not used"  # OpenPoke will not start without one
    # List every worker and create new ones at once, as in the published answers
    settings.recent_agents_limit = settings.matching_agents_limit = settings.similar_agents_limit = 0
    settings.matter_cards = 0
    for name in type(settings).model_fields:
        if name.endswith("_model"):
            setattr(settings, name, model)


@contextmanager
def _clock(moment: str):
    """Set the time OpenPoke sees."""
    instant = datetime.fromisoformat(moment).replace(tzinfo=ZONE)

    class Then(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    with patch.object(timezones, "datetime", Then), patch.object(timezones, "resolve_user_timezone", return_value=ZONE):
        yield


@contextmanager
def _world(names: list[str], summaries: bool):
    """A fresh OpenPoke with this list of workers, writing to a folder of its own."""
    roster, settings = get_agent_roster(), get_settings()
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        (folder / "roster.json").write_text(json.dumps(names))
        memory = get_working_memory_log()
        with (
            patch.object(roster, "_roster_path", folder / "roster.json"),
            patch.object(roster, "_agents", []),
            patch.object(get_execution_agent_logs(), "_base_dir", folder),
            patch.object(get_conversation_log(), "_path", folder / "chat.txt"),
            patch.object(memory, "_path", folder / "memory.txt"),
            patch.object(settings, "conversation_summary_threshold", SUMMARY_EVERY if summaries else 0),
            patch.object(tools, "_EXECUTION_BATCH_MANAGER", None),
        ):
            memory._initialize_file()
            roster.load()
            yield


@contextmanager
def _summaries_must_work():
    """OpenPoke hides a failed summary and carries on with a longer conversation. This keeps the error, to end the chat."""
    summarize, failed = scheduler.summarize_conversation, []

    async def careful():
        for left in reversed(range(0 if failed else CHAT_TRIES)):
            try:
                return await summarize()
            except Exception as exc:
                if not left or isinstance(exc, (OverBudget, ChargeExceeded)):
                    failed.append(exc)
                    raise

    with patch.object(scheduler, "summarize_conversation", careful):
        yield failed


async def _settled() -> None:
    """OpenPoke hands over work and writes summaries in the background, so wait for both."""
    while others := asyncio.all_tasks() - {asyncio.current_task()}:
        await asyncio.gather(*others)


class _Workers:
    def __init__(self) -> None:
        self.given: list[dict[str, str]] = []

    async def execute_agent(self, agent_name: str, instructions: str) -> Any:
        self.given.append({"name": agent_name, "instructions": instructions})
        return SimpleNamespace(success=True)


class _Poke(InteractionAgentRuntime):
    """Stop at the first dispatch. A user notification can precede it in a separate tool round.

    If OpenPoke shows similar workers first, let Poke answer that before stopping, so its final choice counts.
    """

    def __init__(self, conversation: str | None = None, *, scored: bool = False) -> None:
        super().__init__()
        self.conversation, self.shown = conversation, None
        self.scored, self.stop_reason = scored, None
        self.checked = []
        self.workers = tools._EXECUTION_BATCH_MANAGER = _Workers()

    def _load_conversation_transcript(self) -> str:
        return super()._load_conversation_transcript() if self.conversation is None else self.conversation

    def _find_similar_agents(self, tool_call: Any, latest_text: str, **kwargs: Any) -> Any:
        found = super()._find_similar_agents(tool_call, latest_text, **kwargs)
        if found:
            shown = [card["name"] for card in found.payload["similar_agents"]]
            self.checked.append({"name": tool_call.arguments["agent_name"], "shown": shown})
        return found

    async def _next_tool_calls(self, system_prompt, messages, summary):
        await _settled()
        if self.workers.given and not summary.choosing:
            return []
        return await super()._next_tool_calls(system_prompt, messages, summary)

    async def _make_llm_call(self, system_prompt: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
        page = messages[0]["content"]
        if self.shown is None:
            self.shown = listed(page.rpartition("</conversation_history>")[2].partition("</active_agents>")[0])
        for left in reversed(range(CHAT_TRIES if self.conversation is None else 1)):
            try:
                return await super()._make_llm_call(system_prompt, messages)
            except (OverBudget, ChargeExceeded):
                raise
            except Exception as exc:
                if self.scored and isinstance(exc, ModelStop):
                    # The runtime swallows exceptions. Preserve the outcome and never execute a partial tool call.
                    self.stop_reason = exc.reason
                    return {"choices": [{"message": {"content": ""}}]}
                if not left:
                    raise


def _turn(
    text: str, moment: str, conversation: str | None, *, from_worker: bool = False, scored: bool = False
) -> tuple[_Poke, Any]:
    async def go():
        poke = _Poke(conversation, scored=scored)
        result = await (poke.handle_agent_message if from_worker else poke.execute)(text)
        await _settled()
        return poke, result

    with _clock(moment):
        poke, result = asyncio.run(go())
    ran_out = result.error == "Reached tool iteration limit without final response"
    if not result.success and not ran_out and not (scored and result.error == UNRESOLVED_HANDOFF):
        raise RuntimeError(Line.failed or result.error)
    return poke, result


def _verify_card(name: str, expected: str, history: int) -> None:
    """Production logging can skip an append. Don't cache or score a card the worker won't see."""
    saved = list(get_execution_agent_logs().iter_entries(name))
    if not saved or saved[-1][0] != "matter_card" or saved[-1][2] != expected:
        raise RuntimeError(f"Failed to persist matter card for {name}")
    if sum(tag in ("agent_request", "agent_response") for tag, _, _ in saved) != history:
        raise RuntimeError(f"Missing worker history while replaying card for {name}")


def _record(entries: list[tuple]) -> None:
    """Log requests, results and cards: a time, a worker, "request", "result" or "card", and a text."""
    logs = get_execution_agent_logs()
    history = Counter()

    def card(name: str, text: str) -> None:
        covered, _, matter = text.partition("\n")
        with logs.card_snapshot(name) as snapshot:
            if snapshot is None:
                raise RuntimeError(f"Missing worker history while replaying card for {name}")
            logs.record_matter_card(name, matter, int(covered), snapshot)
        # A refusal can leave an older card alongside more recent requests and reports.
        _verify_card(name, text, history[name])

    record = {"request": logs.record_request, "result": logs.record_agent_response, "card": card}
    for moment, name, kind, text in entries:
        with _clock(moment):
            record[kind](name, text)
        if kind != "card":
            history[name] += 1


@contextmanager
def workers(names: list[str], entries: list[tuple]):
    """An OpenPoke whose workers logged these entries."""
    with _world(names, summaries=False):
        _record(entries)
        with patch.object(shortlist, "_read", cache(shortlist._read)):  # the logs won't change now
            yield


def short_list(names: list[str], text: str, recent: int, matching: int, cards: int = 0) -> str:
    """The list that OpenPoke itself writes for this message if it has these workers. Use it inside workers()."""
    settings = get_settings()
    with (
        patch.object(get_agent_roster(), "get_agents", return_value=names),
        patch.object(settings, "recent_agents_limit", recent),
        patch.object(settings, "matching_agents_limit", matching),
        patch.object(settings, "matter_cards", cards),
    ):
        return agent._render_active_agents(text)


@cache
def check_protocol() -> str:
    """The default server compatibility pin says nothing about dispatch after a check.

    Include both sides of the stopping rule even when the initial page and suggestions are identical.
    """
    runtime = jobs.SERVER / "agents/interaction_agent/runtime.py"
    return jobs.fingerprint("batch-v3", runtime.read_text(encoding="utf-8"), Path(__file__).read_text(encoding="utf-8"))


def check(names: list[str], text: str, limit: int, entries: list[tuple], cards: int = 0) -> dict:
    """What route() needs to let OpenPoke check these workers before it creates one. Use it inside workers().

    The example is only there for the fingerprint: another wording or other cards need new answers.
    """
    with _checking(names, limit, cards), patch.object(tools, "logger"):
        example = tools.find_similar_agents("New worker", text)
    known = set(names)
    log = [entry for entry in entries if entry[1] in known]
    # The pilot checked proposals one at a time. A sibling dispatch could change the next card.
    return dict(
        names=names, limit=limit, entries=log, example=example.payload if example else None, protocol=check_protocol(),
        **({"cards": cards} if cards else {}),
    )


@contextmanager
def _checking(names: list[str], limit: int, cards: int = 0):
    """Poke can reach every registered worker, but the check only knows the ones that could be on the list."""
    known, search = set(names), tools.shortlist_agents

    def among(registry, *args, **kwargs):
        return search([name for name in registry if name in known], *args, **kwargs)

    with (
        patch.object(get_settings(), "similar_agents_limit", limit),
        patch.object(get_settings(), "matter_cards", cards),
        patch.object(tools, "shortlist_agents", among),
    ):
        yield


def listed(body: str) -> list[str]:
    return [unescape(name) for name in re.findall(r'<agent name="([^"]*)"', body)]


def _visible(names, body):
    """Override only the display. Tool calls still consult the complete registry."""
    return patch.object(
        agent, "_render_active_agents", return_value=body if body is not None else render(names) or "None"
    )


def prompt(
    text: str,
    moment: str,
    conversation: str = "",
    names: tuple | list = (),
    same_list: bool = False,
    registry: list[str] | None = None,
    body: str | None = None,
) -> str:
    """Exact first user page for blind review, without making a request or loading the private registry."""
    with _visible(names, body):
        return agent.prepare_message_with_history(text, conversation)[0]["content"]


def route(
    text: str,
    moment: str,
    conversation: str = "",
    names: tuple | list = (),
    same_list: bool = False,
    registry: list[str] | None = None,
    body: str | None = None,
    check: dict | None = None,
    *,
    scored: bool = True,
) -> dict:
    """Give Poke one message and see which workers it hands the work to."""
    names, Line.same_list = list(names), same_list
    check = check or dict(names=[], limit=0, entries=[])
    everyone = names if registry is None else registry
    checking = _checking(check["names"], check["limit"], check.get("cards", 0))
    with workers(everyone, check["entries"]), checking:
        if registry is None and body is None:
            poke, result = _turn(text, moment, conversation, scored=scored)
        else:
            if not set(names).issubset(get_agent_roster().get_agents()):
                raise RuntimeError("The displayed list contains an unregistered worker")
            with _visible(names, body):
                poke, result = _turn(text, moment, conversation, scored=scored)
    if poke.shown != names:
        raise RuntimeError("Poke was not shown the list it should have been")
    given = poke.workers.given
    # A follow-up about a deferred worker can stop after another handoff already ran.
    stop_field = "post_handoff_stop_reason" if given else "stop_reason"
    return {
        "gave_to": [g["name"] for g in given],
        "instructions": [g["instructions"] for g in given],
        "reply": result.response,
        **({"checked": poke.checked} if poke.checked else {}),
        **({stop_field: poke.stop_reason} if poke.stop_reason else {}),
    }


def play(turns: list[dict]) -> dict:
    """Play a whole chat. Each turn is a message, and the report that comes back if Poke hands it over.

    Poke sees the workers made in this chat, and OpenPoke writes its own summaries of older messages.
    """
    times = [moment for turn in turns for moment in (turn["at"], turn["back_at"])]
    if times != sorted(times):
        raise ValueError("The chat goes back in time")
    gave = []

    def handed(topic: str, at: str, text: str, poke: _Poke) -> dict:
        by_worker = {}
        for handoff in poke.workers.given:
            by_worker.setdefault(handoff["name"], []).append(handoff["instructions"])
        instructions = ["\n".join(group) for group in by_worker.values()]
        return {"topic": topic, "at": at, "text": text, "names": list(by_worker), "instructions": instructions}

    with _world([], summaries=True), _summaries_must_work() as failed:
        for turn in turns:
            poke, _ = _turn(turn["text"], turn["at"], None)
            gave.append(handed(turn["topic"], turn["at"], turn["text"], poke))
            worker = next((name for name in gave[-1]["names"] if name.strip()), None)
            if worker and turn["report"]:
                poke, _ = _turn(f"[SUCCESS] {worker}: {turn['report']}", turn["back_at"], None, from_worker=True)
                if poke.workers.given:  # Poke passed the task on after the report, so somebody else may have it now
                    gave.append(handed(turn["topic"], turn["back_at"], turn["report"], poke))
            if failed:
                Line.failed = f"{type(failed[0]).__name__}: {failed[0]}"
                raise failed[0]
        return {"gave": gave, "conversation": _Poke()._load_conversation_transcript()}


def _generate_card(name: str, prompt: str) -> str | None:
    settings = get_settings()
    try:
        response = asyncio.run(
            matter_cards.request_chat_completion(
                model=settings.summarizer_model,
                messages=[{"role": "user", "content": prompt}],
                system=matter_cards.PROMPT,
                api_key=settings.openrouter_api_key,
            )
        )
    except ModelStop:
        Line.failed = None  # This is a completed attempt. Don't mask a failure on the next job.
        return None
    choice = response["choices"][0]
    if response.get("error") or choice.get("error") or not choice.get("finish_reason"):
        raise RuntimeError(f"Invalid provider response while writing matter card for {name}")
    try:
        return matter_cards._read_card(response)
    except ValueError:
        return None


def _write_card(name: str, covered: int) -> str | None:
    """Run the production writer's steps strictly. Its background wrapper suppresses infrastructure errors."""
    logs = get_execution_agent_logs()
    with logs.card_snapshot(name) as snapshot:
        request = matter_cards.card_request(name)
        if snapshot is None or request is None or request[1] != covered:
            raise RuntimeError(f"Missing worker history while preparing card for {name}")
        card = request.card if isinstance(request, matter_cards.DraftCard) else _generate_card(name, request[0])
        if card is None:
            return None
        logs.record_matter_card(name, card, covered, snapshot)
    expected = f"{covered}\n{card}"
    _verify_card(name, expected, covered)
    return expected


def write_cards(name: str, work: list) -> dict:
    """The matter cards that OpenPoke writes for one worker, after each of its jobs and at the time of that job.

    If the model returns a broken card, OpenPoke keeps the old one, and so does this. A failed request ends it instead.
    """
    written, refused, covered = [], 0, 0
    with _world([name], summaries=False), patch.object(get_settings(), "matter_cards", 1):
        for job in work:
            _record(job)
            covered += len(job)
            with _clock(job[-1][0]):
                card = _write_card(name, covered)
            if card is not None:
                written.append([job[-1][0], card])
            else:
                refused += 1
    return {"cards": written, **({"refused": refused} if refused else {})}


def dry_run() -> list:
    """Fingerprint requests and saved outcomes, including a delayed handoff and stopped trials."""
    sent = []

    def answer(body: dict) -> dict:
        sent.append(json.loads(json.dumps(body)))
        calls = [("send_message_to_user", {"message": "On it."})]
        if "<new_agent_message>" in json.dumps(body["messages"][0]):
            if len(body["messages"]) > 1:
                calls = [("send_message_to_agent", {"agent_name": "Later", "instructions": "Do it"})]
        else:
            calls += [("send_message_to_agent", {"agent_name": name, "instructions": "Do it"}) for name in ("B", "New")]
        blocks = [{"type": "tool_use", "id": f"call-{n}", "name": a, "input": b} for n, (a, b) in enumerate(calls)]
        return {
            "stop_reason": "tool_use",
            "content": blocks,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }

    use(HAIKU)
    Line.ledger = SimpleNamespace(reserve=lambda *_: "", settle=lambda *_: None)
    Line.rehearse = answer
    Line.reset()
    moment, chat = "2027-09-21T13:18", "\n".join(f"<user_message>line {n}</user_message>" for n in range(12))
    saved = [
        route("ok", moment, chat, ["A", "B"], same_list, ["A", "B", "C"], body)
        for same_list, body in ((True, None), (False, render(["A"]) + "\nneutral\n" + render(["B"])))
    ]
    turn = {"topic": "t", "text": "hello", "report": "Done.", "at": moment, "back_at": "2027-09-21T13:20"}
    later = {"text": "thanks", "report": "", "at": "2027-09-21T13:22", "back_at": "2027-09-21T13:24"}
    saved.append(play([turn, {**turn, **later}]))
    for reason in TERMINAL_STOPS:
        Line.reset()
        Line.rehearse = lambda body, stop=reason: {
            "stop_reason": stop,
            "content": [],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        saved.append(route("ok", moment, chat, ["A"], registry=["A"]))
    return [ANTHROPIC, VERSION, sent, saved]
