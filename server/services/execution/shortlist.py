"""The short list of agents that Poke sees, which stays about the same length however many agents there are."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from ...config import get_settings
from .log_store import get_execution_agent_logs
from .matter_cards import draft_card

_PREVIEW = 200  # characters of a request or a result


@dataclass(frozen=True)
class AgentCard:
    """What Poke needs to recognise an agent. Empty strings mean that nothing was logged yet."""

    name: str
    last_used: str = ""
    first_request: str = ""
    latest_result: str = ""
    matter: str = ""  # replaces the request and the result once the agent has a matter card


def shortlist_agents(
    names: list[str], message: str, recent: int, matching: int, *,
    snapshot: dict[str, tuple[AgentCard, str]] | None = None,
) -> list[AgentCard]:
    """The most recently used agents, latest first, and then the ones that best match the message and aren't there yet.

    Any logged activity counts as use, because a reminder can start an agent without a request from Poke. On a tie, the
    agent that was created later comes first. Parallel checks can share one batch's reads.
    """
    cards, told, matters = {}, {}, get_settings().matter_cards > 0
    if snapshot is None:
        snapshot = {}
    for name in reversed(names):
        if name not in snapshot:
            snapshot[name] = _read(name, matters)
        cards[name], told[name] = snapshot[name]
    latest = sorted(cards, key=lambda name: cards[name].last_used, reverse=True)[: max(0, recent)]
    scores = _bm25(message, told) if matching > 0 else {}
    # Keep the newest-first order for ties, regardless of which query word matched first.
    matches = (name for name in cards if name in scores)
    best = sorted(matches, key=scores.get, reverse=True)[:matching]
    return [cards[name] for name in dict.fromkeys(latest + best)]


def _read(name: str, matters: bool = False) -> tuple[AgentCard, str]:
    """An agent's card, and the text to search: its name and its matter card, or everything it was asked to do."""
    last_used = latest_result = matter = draft = ""
    requests: list[str] = []
    for tag, timestamp, text in get_execution_agent_logs().iter_entries(name):
        if tag == "matter_card":
            matter = draft or text.partition("\n")[2]
            continue  # not a use of the agent
        last_used = timestamp or last_used
        if tag == "agent_request":
            requests.append(text)
        elif tag == "agent_response":
            latest_result = text
            if matters:
                draft = draft_card(text, timestamp)
    # Cover old cards and the interval before a background update commits.
    matter = draft or matter
    if matters and matter:
        return AgentCard(name, last_used, matter=matter), f"{name} {matter}"
    card = AgentCard(name, last_used, _preview(requests[0] if requests else ""), _preview(latest_result))
    return card, " ".join([name, *requests])


def _preview(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= _PREVIEW else line[: _PREVIEW - 1].rstrip() + "…"


def _bm25(query: str, texts: dict[str, str]) -> dict[str, float]:
    """Score the texts that share a word with the query. Rare words count more, and long texts are held back a little."""
    words = {name: Counter(_words(text)) for name, text in texts.items()}
    found_in = Counter(word for counts in words.values() for word in counts)
    average = sum(counts.total() for counts in words.values()) / max(1, len(words))
    scores: dict[str, float] = {}
    for word in sorted(set(_words(query)) & found_in.keys()):
        rarity = math.log((len(words) + 1) / (found_in[word] + 0.5))
        for name, counts in words.items():
            if count := counts[word]:
                length = 1.2 * (0.25 + 0.75 * counts.total() / average)
                scores[name] = scores.get(name, 0.0) + rarity * 2.2 * count / (count + length)
    return scores


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())
