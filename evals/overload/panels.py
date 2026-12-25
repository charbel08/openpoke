"""Matched views of a single frozen worker registry. Only what Poke sees varies."""

from __future__ import annotations

import random
import re
from html import escape

from evals.overload import memory
from evals.overload.jobs import fingerprint
from evals.overload.padding import CLOSE, gap, pad

SIZES = (10, 30, 100, 300, 1000)
A = tuple(map(str, SIZES))
B = ("10, long prompt", "10, prose")
C = ("10, history+ list+", "10, history+ list-", "10, history- list+", "10, history- list-")
CELLS = ("task+ list+", "task+ list-", "task- list+", "task- list-")
MIXED = {size: tuple(f"{size}, mixed, {cell}" for cell in CELLS) for size in ("10", "1000")}
SAME = ("10, same message", "1000, same message")
D = (*MIXED["10"], *MIXED["1000"], *SAME)
ARMS = A + B + C + D
FILLER = dict(zip(B, ("neutral", "prose")))
TRIES = 3  # the most often a question can be asked, because make measures the filler for this many


def _masked(history: str, owner: str) -> str:
    """The log may escape a name once when storing it, and again when rendering history."""
    forms = {owner}
    for _ in range(2):
        forms |= {escape(s, quote=quoted) for s in forms for quoted in (False, True)}
    pattern = "|".join(re.escape(s) for s in sorted(forms, key=len, reverse=True))
    return re.sub(rf"(?<!\w)(?:{pattern})(?!\w)", "[worker]", history, flags=re.IGNORECASE)


def questions(person: dict) -> list[dict]:
    """The frozen questions, and the ones that the chat itself provides."""
    return [*person["questions"], *memory.drafts(person)]


def fits(q: dict, arm: str) -> bool:
    return (q["kind"] == "draft") == (arm in SAME)


def exclusion(person: dict, q: dict, arm: str) -> str | None:
    """Return a reason for omitting the entire contrast, before any model calls."""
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
    if arm in C or (arm in D and arm not in SAME):
        if q["kind"] != "follow-up":
            return "not a follow-up"
        if arm in D and q["hint"] == "short":
            return "means nothing without the chat"
        if _masked(q["text"], q["right"][0]) != q["text"]:
            return "owner named in current request"
        if _masked(person["conversation"], q["right"][0]) == person["conversation"]:
            return "owner absent from history"
        if len(workers - set(q["similar"]) - right) < 10:
            return "too few dissimilar workers"
        if arm in D:
            rest = memory.without(person, q["right"][0])
            if rest is None:
                return "part of the task is only in the summary"
            if _masked(rest, q["right"][0]) != rest:
                return "owner named in another task"
    return None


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
    if arm in D:
        return _mixed(person, q, arm, attempt)
    others = [n for n in person["workers"] if n not in right]
    rng = random.Random(f"{q['id']}/{attempt}")
    rng.shuffle(others)
    kept = right | set(others[: size - len(right)])
    visible = [n for n in person["workers"] if n in kept]
    if arm in (C[1], C[3]):
        excluded = kept | set(q["similar"])
        visible[visible.index(q["right"][0])] = next(n for n in others if n not in excluded)
    return visible


def _mixed(person: dict, q: dict, arm: str, attempt: int) -> list[str]:
    """The same workers as in A in a random order, with the right one near the start, the middle and then the end."""
    size, (right,) = arm.split(",")[0], q["right"]
    listed = names(person, q, size, attempt)
    rng = random.Random(f"{q['id']}/{attempt}/mixed")
    place = rng.choice([i for i in range(len(listed)) if i * TRIES // len(listed) == attempt - 1])
    others = [n for n in listed if n != right]
    rng.shuffle(others)
    slot = [right]
    if arm.endswith("list-"):  # with all 1,000 listed there is nobody left to put there
        slot = list(set(names(person, q, C[1], attempt)) - set(listed)) if size == "10" else []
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
    if arm in (C[2], C[3]):
        history = _masked(history, q["right"][0])
    if arm in D and "task-" in arm:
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
