"""A short card for each agent that says which matter it has. It is rewritten after every job."""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from datetime import datetime
from typing import NamedTuple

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

Use only what you are given. Never guess a name, a date or an outcome. Leave out how the worker was told to do its job, such as asking before it sends anything, and what is merely not known yet. A draft, an approval or an instruction to send is not evidence of sending. Only report an email as sent when a worker explicitly confirms sending it. Keep earlier facts that still help to recognise the matter."""

_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_updates: set[asyncio.Task] = set()  # asyncio itself only keeps weak references


def _when(timestamp: str) -> str:
    try:
        return datetime.fromisoformat(timestamp).strftime("%A %d %B %Y, %H:%M")
    except ValueError:
        return "unknown time"


def draft_status(report: str, timestamp: str) -> str:
    """The Status line for an email draft, or nothing for any other report. A draft is never evidence of delivery."""
    lines = report.strip().splitlines()
    if not lines:
        return ""
    first = lines[0].strip().replace("**", "")
    if re.fullmatch(r"(?:email )?draft(?: email)?[:.]?", first, re.I):
        lines = lines[1:]
    headers = {}
    for line in lines:
        if not headers and not line.strip():
            continue
        field, sep, value = line.replace("**", "").strip().partition(":")
        field = field.strip().lower()
        if sep and (
            (field == "sent" and re.search(r"\d", value))
            or (field == "status" and value.strip().lower() in ("sent", "delivered"))
        ):
            return ""  # A delivery record, not a bare draft. Don't inspect the message body.
        if not sep or field not in ("to", "cc", "bcc", "subject"):
            break
        headers.setdefault(field, value.strip()[:100].rstrip())
    if not headers.get("to") or not headers.get("subject"):
        return ""
    return (
        f"Status: Email draft to {headers['to']} about {headers['subject']}, "
        f"returned {_when(timestamp)}. Sending unconfirmed."
    )


def with_draft(card: str, status: str) -> str:
    """Replace only the Status line, so that the card still says what the agent has worked on."""
    return re.sub(r"(?m)^Status:.*$", lambda _: status, card) if status else card


class CardRequest(NamedTuple):
    text: str
    covered: int  # log entries that the new card will include
    draft: str  # the Status line to use if the latest report is an email draft


def card_request(agent_name: str) -> CardRequest | None:
    """What the card's writer needs, or None when the card is up to date."""
    card, covered, draft = "", 0, ""
    entries: list[str] = []
    for tag, timestamp, text in get_execution_agent_logs().iter_entries(agent_name):
        if tag == "matter_card":
            count, _, card = text.partition("\n")
            covered = int(count)
            card = with_draft(card, draft)  # Older writers could mislabel a draft as sent.
        elif tag in ("agent_request", "agent_response"):
            if tag == "agent_response":
                draft = draft_status(text, timestamp)
            kind = "Asked to" if tag == "agent_request" else "Reported"
            entries.append(f"[{_when(timestamp)}] {kind}: {text[:_LONGEST]}")
    if len(entries) <= covered:
        return None
    happened = "\n\n".join(entries[covered:])
    text = f"Worker: {agent_name}\n\nCurrent card:\n{card or 'None'}\n\nWhat happened since:\n{happened}"
    return CardRequest(text, len(entries), draft)


def refresh_matter_card(agent_name: str) -> None:
    """Update the card in the background after a job, so that neither the user nor a reminder waits for it."""
    if get_settings().matter_cards > 0:
        task = asyncio.get_running_loop().create_task(update_matter_card(agent_name))
        _updates.add(task)
        task.add_done_callback(_updates.discard)


def _read_card(response: dict, draft: str = "") -> str:
    """Only a complete card can replace the old one and advance its coverage. The model never writes a draft's status."""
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
    card = with_draft("\n".join(lines), draft)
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
                response = await request_chat_completion(
                    model=settings.summarizer_model,
                    messages=[{"role": "user", "content": request.text}],
                    system=PROMPT,
                    api_key=settings.openrouter_api_key,
                )
                logs.record_matter_card(agent_name, _read_card(response, request.draft), request.covered, snapshot)
    except Exception as exc:
        logger.warning(f"[{agent_name}] Matter card not updated: {exc}")
