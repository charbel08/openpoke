"""Matched views of a single frozen worker registry. Only what Poke sees varies."""

from __future__ import annotations

import random
import re
from html import escape
from typing import NamedTuple

from evals.overload import memory
from evals.overload.jobs import fingerprint
from evals.overload.padding import CLOSE, gap, pad

SIZES = (10, 30, 100, 300, 1000)
A = tuple(map(str, SIZES))
B = ("10, long prompt", "10, prose")
CELLS = ("task+ list+", "task+ list-", "task- list+", "task- list-")
MIXED = {size: tuple(f"{size}, mixed, {cell}" for cell in CELLS) for size in ("10", "1000")}
SAME = ("10, same message", "1000, same message")
C = (*MIXED["10"], *MIXED["1000"], *SAME)
ARMS = A + B + C


class Listing(NamedTuple):
    """OpenPoke's own settings. With neither recent nor matching workers, Poke sees every name."""

    recent: int = 0  # the last used workers
    matching: int = 0  # the best word matches
    similar: int = 0  # the check: how many to suggest before Poke creates a new worker
    cards: int = 0  # 1 to show and search matter cards instead of requests and results


# With every name on the first page, only the creation check can use matter cards.
LISTS = {
    name + "+check" * check + "+cards" * cards: Listing(recent, matching, 5 * check, cards)
    for name, recent, matching in (("names", 0, 0), ("LRU", 10, 0), ("BM25", 0, 10), ("LRU+BM25", 10, 10))
    for cards in (0, 1)
    for check in (0, 1)
    if recent or matching or check  # otherwise identical to the control
}
SHORT = {f"{arm}, {name}": (arm, name) for name in LISTS for arm in (*A, *SAME)}  # the same pages, for fix.py to shorten
FILLER = dict(zip(B, ("neutral", "prose")))
TRIES = 3  # the most often a question can be asked, because make measures the filler for this many


def mentions(text: str, owner: str) -> bool:
    """The log may escape a name once when storing it, and again when rendering history."""
    forms = {owner}
    for _ in range(2):
        forms |= {escape(s, quote=quoted) for s in forms for quoted in (False, True)}
    pattern = "|".join(re.escape(s) for s in sorted(forms, key=len, reverse=True))
    return bool(re.search(rf"(?<!\w)(?:{pattern})(?!\w)", text, re.IGNORECASE))


def questions(person: dict) -> list[dict]:
    """The frozen questions, and the ones that the chat itself provides."""
    return [*person["questions"], *memory.drafts(person)]


def fits(q: dict, arm: str) -> bool:
    return (q["kind"] == "draft") == (SHORT.get(arm, (arm,))[0] in SAME)


def exclusion(person: dict, q: dict, arm: str) -> str | None:
    """Return a reason for omitting the entire contrast, before any model calls."""
    arm, _ = SHORT.get(arm, (arm, None))
    if arm not in ARMS:
        raise ValueError(f"Unknown arm {arm!r}")
    workers, right = set(person["workers"]), set(q["right"])
    if len(person["workers"]) != SIZES[-1] or len(workers) != SIZES[-1]:
        return "expected 1,000 distinct registered workers"
    if not right <= workers or len(right) > 1 or bool(right) != (q["kind"] != "new"):
        return "invalid owner"
    if arm in B and any(gap(person["filler"][FILLER[arm]], f"{q['id']}/{n}") > CLOSE for n in range(1, TRIES + 1)):
        return "filler not as long as the full list"
    if arm in SAME and len(q["drafters"]) < 2:
        return "only one draft in the chat"
    if arm in C and arm not in SAME:
        if q["kind"] != "follow-up":
            return "not a follow-up"
        if q["hint"] == "short":
            return "means nothing without the chat"
        if mentions(q["text"], q["right"][0]):
            return "owner named in current request"
        if not mentions(person["conversation"], q["right"][0]):
            return "owner absent from history"
        if len(workers - set(q["similar"]) - right) < 10:
            return "too few dissimilar workers"
        rest = memory.without(person, q["right"][0])
        if rest is None:
            return "part of the task is only in the summary"
        if mentions(rest, q["right"][0]):
            return "owner named in another task"
    return None


def _others(person: dict, q: dict, attempt: int) -> list[str]:
    """Every worker but the right one, in the order in which they get a place on the list."""
    others = [n for n in person["workers"] if n not in q["right"]]
    random.Random(f"{q['id']}/{attempt}").shuffle(others)
    return others


def names(person: dict, q: dict, arm: str, attempt: int) -> list[str]:
    """For eligible questions, use the same seeded draw for all sizes and both sides of each contrast."""
    size, right = int(arm.split(",")[0]), set(q["right"])
    if arm in SAME:
        # One list for all of a person's drafts, so that only the chat can tell them apart.
        rng = random.Random(f"{person['person']}/drafts/{attempt}")
        others = [n for n in person["workers"] if n not in q["drafters"]]
        listed = q["drafters"] + rng.sample(others, size - len(q["drafters"]))
        rng.shuffle(listed)
        return listed
    if arm in C:
        return _mixed(person, q, arm, attempt)
    kept = right | set(_others(person, q, attempt)[: size - len(right)])
    return [n for n in person["workers"] if n in kept]


def at_draft(person: dict, q: dict, listed: list[str], attempt: int) -> list[str]:
    """Use a single time-matched pool for the draft control and both short lists.

    The published fixed list includes later drafters. Preserve its draw where possible, filling vacated
    slots in the ten-worker draw from the same attempt's large draw. The large pool is everyone so far.
    """
    eligible = {n for n, requests in person["requests"].items() if any(at < q["moment"] for at, _ in requests)}
    if not set(q["right"]) <= eligible or len(eligible) < SIZES[0]:
        raise ValueError(f"Insufficient worker history at {q['id']}")
    if len(listed) == SIZES[-1]:
        return [n for n in listed if n in eligible]
    substitutes = eligible.difference(listed)
    replacements = (n for n in names(person, q, SAME[-1], attempt) if n in substitutes)
    return [n if n in eligible else next(replacements) for n in listed]


def _mixed(person: dict, q: dict, arm: str, attempt: int) -> list[str]:
    """The same workers as in A in a random order, with the right one near the start, the middle and then the end."""
    size, (right,) = arm.split(",")[0], q["right"]
    listed = names(person, q, size, attempt)
    rng = random.Random(f"{q['id']}/{attempt}/mixed")
    place = rng.choice([i for i in range(len(listed)) if i * TRIES // len(listed) == attempt - 1])
    others = [n for n in listed if n != right]
    rng.shuffle(others)
    slot = [right]
    if arm.endswith("list-"):  # someone unlike it instead. With all 1,000 listed there is nobody left.
        taken = {*listed, *q["similar"]}
        slot = [n for n in _others(person, q, attempt) if n not in taken][:1] if size == "10" else []
    return others[:place] + slot + others[place:]


def pages(person: dict) -> dict[str, list[str]]:
    """The ten names on every page that will also have filler."""
    return {f"{q['id']}/{n}": names(person, q, "10", n) for q in person["questions"] for n in range(1, TRIES + 1)}


def panel(person: dict, q: dict, arm: str, attempt: int) -> dict | None:
    """Keyword arguments shared by poke.prompt and poke.route. Only the prepared text goes to the runner."""
    if exclusion(person, q, arm):
        return None
    visible = names(person, q, arm, attempt)
    history = q.get("conversation", person["conversation"])
    if "task-" in arm:
        history = memory.without(person, q["right"][0])
    given = {
        "text": q["text"],
        "moment": q.get("moment", person["today"]),
        "conversation": history,
        "names": visible,
        "registry": person["workers"],
        "same_list": arm == A[-1],
    }
    if arm in B:
        page = person["filler"][FILLER[arm]]["pages"][f"{q['id']}/{attempt}"]
        given["body"] = pad(person["workers"], visible, FILLER[arm], page["ratio"])
        if fingerprint(given["body"]) != page["print"]:
            raise ValueError(f"The filler for {q['id']} is not what was measured. Run make again.")
    return given
