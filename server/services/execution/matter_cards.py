"""A short card for each agent that says which matter it has. It is rewritten after every job."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime

from ...config import get_settings
from ...logging_config import logger
from ...openrouter_client import request_chat_completion
from .log_store import get_execution_agent_logs

_LONGEST = 2_000  # characters of one request or result that the card's writer reads
_CARD = 900  # reject oversized cards to keep the previous status intact

PROMPT = """You keep the index card of one worker in a personal assistant.

Each worker looks after one matter for the user, such as an order, a booking or a complaint. The assistant has hundreds of workers and sees only their cards. When the user writes again, perhaps months later, it has to tell from the cards which worker already has the matter. Users rarely repeat the worker's name. They describe the situation in their own words, mention whoever is handling it now, or just ask for the next step.

You get the worker's name, its current card if it has one, and what happened since. Reply with only the new card: these four lines, under 90 words in all.

Matter: what the user wants, for whom and where, in one plain sentence. Describe the whole matter, not the latest step.
People: every other person, company and place involved, including anyone who took over.
Status: what was asked for and when, and what has been reported back. If nothing was reported yet, stop after when it was asked. Write dates out, like Friday 18 December 2026.
Also: 5 to 10 everyday words or short phrases that the user might use for this and that aren't above, such as what the thing is for or what went wrong.

Use only what you are given. Never guess a name, a date or an outcome. Leave out how the worker was told to do its job, such as asking before it sends anything, and what is merely not known yet. Keep earlier facts that still help to recognise the matter."""

_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_updates: set[asyncio.Task] = set()  # asyncio itself only keeps weak references


def _when(timestamp: str) -> str:
    try:
        return datetime.fromisoformat(timestamp).strftime("%A %d %B %Y, %H:%M")
    except ValueError:
        return "unknown time"


def card_request(agent_name: str) -> tuple[str, int] | None:
    """What to send to rewrite this agent's card, and how many log entries that covers. None if nothing is new."""
    card, covered = "", 0
    entries: list[str] = []
    for tag, timestamp, text in get_execution_agent_logs().iter_entries(agent_name):
        if tag == "matter_card":
            count, _, card = text.partition("\n")
            covered = int(count)
        elif tag in ("agent_request", "agent_response"):
            kind = "Asked to" if tag == "agent_request" else "Reported"
            entries.append(f"[{_when(timestamp)}] {kind}: {text[:_LONGEST]}")
    if len(entries) <= covered:
        return None
    happened = "\n\n".join(entries[covered:])
    return f"Worker: {agent_name}\n\nCurrent card:\n{card or 'None'}\n\nWhat happened since:\n{happened}", len(entries)


def refresh_matter_card(agent_name: str) -> None:
    """Update the card in the background after a job, so that neither the user nor a reminder waits for it."""
    if get_settings().matter_cards > 0:
        task = asyncio.get_running_loop().create_task(update_matter_card(agent_name))
        _updates.add(task)
        task.add_done_callback(_updates.discard)


def _read_card(response: dict) -> str:
    """Only a complete card can replace the old one and advance its coverage."""
    choice = response["choices"][0]
    if choice.get("finish_reason") != "stop" or choice.get("error") or choice["message"].get("refusal"):
        raise ValueError("the model did not finish the card")
    answer = choice["message"].get("content") or ""
    _, found, rest = answer.replace("**", "").partition("Matter:")
    lines = [line.strip() for line in (found + rest).splitlines() if line.strip()]
    fields = ("Matter:", "People:", "Status:", "Also:")
    if len(lines) != len(fields) or any(
        not line.startswith(field) or not line[len(field) :].strip() for line, field in zip(lines, fields)
    ):
        raise ValueError("the model did not return all four card fields")
    card = "\n".join(lines)
    if len(card) > _CARD:
        raise ValueError("the model returned an oversized card")
    return card


async def update_matter_card(agent_name: str) -> None:
    """Bring the agent's card up to date. If that fails, the old card stays and the next job tries again."""
    settings, logs = get_settings(), get_execution_agent_logs()
    try:
        async with _locks[agent_name]:  # two jobs of one agent can finish together
            with logs.card_snapshot(agent_name) as snapshot:
                if snapshot is None:
                    return
                request = card_request(agent_name)
                if request is None:
                    return
                text, covered = request
                response = await request_chat_completion(
                    model=settings.summarizer_model,
                    messages=[{"role": "user", "content": text}],
                    system=PROMPT,
                    api_key=settings.openrouter_api_key,
                )
                logs.record_matter_card(agent_name, _read_card(response), covered, snapshot)
    except Exception as exc:
        logger.warning(f"[{agent_name}] Matter card not updated: {exc}")
