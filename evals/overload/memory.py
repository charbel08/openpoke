"""Cuts a frozen chat into turns, so that one task can be taken out of it or the chat can stop earlier.

A turn is a user message and everything until the next one. OpenPoke finishes one before it starts another, so a turn
belongs to a single task."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from html import unescape

# Everything OpenPoke writes in its log. "wait" is Poke's note to itself when it decides to say nothing.
ENTRY = re.compile(r'<(user_message|agent_message|poke_reply|wait) timestamp="([^"]*)">(.*?)</\1>\n*', re.S)
SEND = "That looks good, send it."  # names nothing, so only the chat can say what it is about
DRAFTS = 6  # the most per person


def turns(conversation: str) -> tuple[str, list[dict]]:
    """The summary, and then each turn with the workers who reported in it. The first turn can lack its beginning."""
    entries = list(ENTRY.finditer(conversation))
    if not entries:
        return conversation, []
    found = []
    for entry in entries:
        kind, at, text = entry.groups()
        if kind == "user_message" or not found:
            whole = kind == "user_message"
            found.append(dict(whole=whole, at=at[:16].replace(" ", "T"), raw="", workers=[], draft=False))
        turn = found[-1]
        turn["raw"], turn["end"] = turn["raw"] + entry[0], at[:16].replace(" ", "T")
        if report := re.match(r"\s*\[SUCCESS\] (.*?):\s*(To:)?", unescape(unescape(text)), re.S):
            turn["workers"].append(report[1])
            turn["draft"] = bool(report[2])
    head = conversation[: entries[0].start()]
    if head + "".join(t["raw"] for t in found) != conversation:
        raise ValueError("The chat has text outside its messages")
    return head, found


def reports(conversation: str) -> list[tuple[str, str, str]]:
    """The time, worker and text of each report that the chat still has in full."""
    found = []
    for kind, at, text in ENTRY.findall(conversation):
        report = re.match(r"\s*\[SUCCESS\] (.*?):\s*(.*)", unescape(unescape(text)), re.S)
        if kind == "agent_message" and report:
            found.append((at[:16].replace(" ", "T"), report[1], report[2].strip()))
    return found


def _own(person: dict, worker: str, found: list[dict]) -> list[dict]:
    given = {at[:16] for at, _ in person["requests"][worker]}
    return [t for t in found if worker in t["workers"] or (t["whole"] and t["at"] in given)]


def without(person: dict, worker: str) -> str | None:
    """The chat as if this worker's task had never come up. None if part of the task is only in the summary."""
    head, found = turns(person["conversation"])
    own = _own(person, worker, found) if found else []
    if not own or not own[0]["whole"] or min(at for at, _ in person["requests"][worker])[:16] < found[0]["at"]:
        return None
    return (head + "".join(t["raw"] for t in found if t not in own)).rstrip("\n")


def newer(person: dict, worker: str) -> int:
    """How many reports from others came after this worker's last one."""
    order = [w for t in turns(person["conversation"])[1] for w in t["workers"]]
    return order[::-1].index(worker)


def drafts(person: dict) -> list[dict]:
    """The same message after each worker's latest draft. The chat stops where the user had just been shown it."""
    head, found = turns(person["conversation"])
    latest = {}
    for n, turn in enumerate(found):
        if turn["draft"] and turn["workers"][-1] in person["requests"]:
            latest.pop(turn["workers"][-1], None)
            latest[turn["workers"][-1]] = n
    chosen = list(latest.items())[-DRAFTS:]
    return [
        dict(
            id=f"{person['person']}-draft-{number}",
            kind="draft",
            hint="short",
            text=SEND,
            right=[worker],
            similar=[],
            drafters=[w for w, _ in chosen],  # always listed, so that each of them could be the answer
            moment=(datetime.fromisoformat(found[n]["end"]) + timedelta(minutes=2)).isoformat()[:16],
            conversation=(head + "".join(t["raw"] for t in found[: n + 1])).rstrip("\n"),
        )
        for number, (worker, n) in enumerate(chosen, 1)
    ]
