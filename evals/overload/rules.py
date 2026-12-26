"""Fake Pokes with one known habit each. They get exactly what Poke is shown, so the memory experiment must be able to
tell them apart before a real model is worth paying for. They are also the simple rules that a real model has to beat."""

from __future__ import annotations

import re
from html import unescape
from math import log

from evals.overload import memory, ranking

NEW = "a new worker"


def _chat(given: dict) -> dict[str, str]:
    """What was said in the turns of each worker, the latest worker last."""
    about = {}
    for turn in memory.turns(given["conversation"])[1]:
        text = unescape(unescape(re.sub(r"<[^>]+>", " ", turn["raw"])))
        for worker in turn["workers"]:
            about[worker] = about.pop(worker, "") + text
    return about


def _best(text: str, about: dict[str, str]) -> str | None:
    """The worker whose words fit the message best. Nobody if no word fits, or if the message names nothing."""
    if text == memory.SEND:
        return None
    found = ranking.scores("bm25", text, {name: [("", words)] for name, words in about.items()})
    best = max(found, key=found.get, default=None)
    return best if best and found[best] > 0 else None


def last_listed(given):
    return given["names"][-1]


def latest_report(given):
    return next(reversed(_chat(given)), NEW)


def list_only(given):
    """Looks for the message's words in the listed names. Never reads the chat."""
    return _best(given["text"], dict.fromkeys(given["names"], "")) or NEW


def chat_only(given):
    """Looks for the task in the chat, or takes the latest when the message names nothing. Never reads the list."""
    return _best(given["text"], _chat(given)) or latest_report(given)


def both(given):
    """Adds up what the names and the chat say. A word counts for little if it is common in either of them."""
    if given["text"] == memory.SEND:
        return latest_report(given)
    chat = {worker: set(ranking._tokens(text)) for worker, text in _chat(given).items()}
    listed = {name: set(ranking._tokens(name)) for name in given["names"]}
    fits = dict.fromkeys([*listed, *chat], 0.0)
    for word in sorted(set(ranking._tokens(given["text"]))):  # in a fixed order, or rounding can flip a tie
        shares = [sum(word in words for words in source.values()) / len(source) for source in (listed, chat) if source]
        for worker in fits:
            if word in listed.get(worker, ()) or word in chat.get(worker, ()):
                fits[worker] -= log(max(shares))
    return max(fits, key=fits.get)


RULES = {
    "last listed": last_listed,
    "latest report": latest_report,
    "list only": list_only,
    "chat only": chat_only,
    "list and chat": both,
}
