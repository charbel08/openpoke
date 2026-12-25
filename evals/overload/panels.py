"""Matched views of a single frozen worker registry. Only what Poke sees varies."""

from __future__ import annotations

import random
import re
from html import escape

from evals.overload.jobs import fingerprint
from evals.overload.padding import CLOSE, gap, pad

SIZES = (10, 30, 100, 300, 1000)
A = tuple(map(str, SIZES))
B = ("100, no lookalikes", "100, lookalikes")
C = ("10, long prompt", "10, prose")
D = ("10, history+ list+", "10, history+ list-", "10, history- list+", "10, history- list-")
ARMS = A + B + C + D
FILLER = dict(zip(C, ("neutral", "prose")))
TRIES = 3  # the most often a question can be asked, because make measures the filler for this many


def _masked(history: str, owner: str) -> str:
    """The log may escape a name once when storing it, and again when rendering history."""
    forms = {owner}
    for _ in range(2):
        forms |= {escape(s, quote=quoted) for s in forms for quoted in (False, True)}
    pattern = "|".join(re.escape(s) for s in sorted(forms, key=len, reverse=True))
    return re.sub(rf"(?<!\w)(?:{pattern})(?!\w)", "[worker]", history, flags=re.IGNORECASE)


def exclusion(person: dict, q: dict, arm: str) -> str | None:
    """Return a reason for omitting the entire contrast, before any model calls."""
    if arm not in ARMS:
        raise ValueError(f"Unknown arm {arm!r}")
    workers, right = set(person["workers"]), set(q["right"])
    if len(person["workers"]) != SIZES[-1] or len(workers) != SIZES[-1]:
        return "expected 1,000 distinct registered workers"
    if not right <= workers or len(right) > 1 or bool(right) != (q["kind"] != "new"):
        return "invalid owner"
    if arm in B:
        similar, selected = set(q["similar"]), set(q["lookalikes"])
        if len(selected) != 5 or len(q["lookalikes"]) != 5:
            return "need five distinct lookalikes"
        if not selected <= similar or not selected <= workers or right & similar:
            return "invalid lookalikes"
        if len(workers - similar) < 100:
            return "too few dissimilar workers"
    if arm in C and any(gap(person["filler"][FILLER[arm]], f"{q['id']}/{n}") > CLOSE for n in range(1, TRIES + 1)):
        return "filler not as long as the full list"
    if arm in D:
        if q["kind"] != "follow-up":
            return "not a follow-up"
        if _masked(q["text"], q["right"][0]) != q["text"]:
            return "owner named in current request"
        if _masked(person["conversation"], q["right"][0]) == person["conversation"]:
            return "owner absent from history"
        if len(workers - set(q["similar"]) - right) < 10:
            return "too few dissimilar workers"
    return None


def names(person: dict, q: dict, arm: str, attempt: int) -> list[str]:
    """For eligible questions, use the same seeded draw for all sizes and both sides of each contrast."""
    size, right = int(arm.split(",")[0]), set(q["right"])
    others = [n for n in person["workers"] if n not in right]
    rng = random.Random(f"{q['id']}/{attempt}")
    rng.shuffle(others)
    if arm in B:
        similar = set(q["similar"])
        others = [n for n in others if n not in similar]
    kept = right | set(others[: size - len(right)])
    visible = [n for n in person["workers"] if n in kept]
    if arm == B[1]:
        # Only the five selected distractor slots change. Even the owner's rank stays fixed.
        candidates = [i for i, name in enumerate(visible) if name not in right]
        for i, name in zip(rng.sample(candidates, 5), q["lookalikes"], strict=True):
            visible[i] = name
    if arm in (D[1], D[3]):
        excluded = kept | set(q["similar"])
        visible[visible.index(q["right"][0])] = next(n for n in others if n not in excluded)
    return visible


def pages(person: dict) -> dict[str, list[str]]:
    """The ten names on every page that will also have filler."""
    return {f"{q['id']}/{n}": names(person, q, "10", n) for q in person["questions"] for n in range(1, TRIES + 1)}


def panel(person: dict, q: dict, arm: str, attempt: int) -> dict | None:
    """Keyword arguments shared by poke.prompt and poke.route. Only the prepared text goes to the runner."""
    if exclusion(person, q, arm):
        return None
    visible = names(person, q, arm, attempt)
    history = person["conversation"]
    if arm in (D[2], D[3]):
        history = _masked(history, q["right"][0])
    given = {
        "text": q["text"],
        "moment": person["today"],
        "conversation": history,
        "names": visible,
        "registry": person["workers"],
        "same_list": arm == A[-1],
    }
    if arm in C:
        page = person["filler"][FILLER[arm]]["pages"][f"{q['id']}/{attempt}"]
        given["body"] = pad(person["workers"], visible, FILLER[arm], page["ratio"])
        if fingerprint(given["body"]) != page["print"]:
            raise ValueError(f"The filler for {q['id']} is not what was measured. Run make again.")
    return given
