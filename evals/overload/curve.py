"""The test itself: the same message and conversation with shorter and longer lists of workers."""

from __future__ import annotations

import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

from evals.overload.jobs import fingerprint, openpoke

SIZES = (10, 30, 100, 300, 1000)
ARMS = (*map(str, SIZES), "100, no lookalikes", "100, lookalikes", "10, long prompt")
# Chosen before any paid run.
MAIN = (("10", "1000"), ("10", "100"), ("100", "1000"))
WHY = (("10", "10, long prompt"), ("10, long prompt", "1000"), ("100, no lookalikes", "100, lookalikes"))
OUTCOMES = ("right", "duplicate", "wrong worker", "right plus extra", "no worker")


def load(folder: Path) -> dict[str, dict]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))}


def names(person: dict, question: dict, arm: str, attempt: int) -> list[str]:
    """The right worker, if there is one, and a random choice of the others, oldest first as OpenPoke lists them.

    Longer lists contain the shorter ones. Each try makes another choice.
    """
    size, right, similar = int(arm.split(",")[0]), question["right"], question["lookalikes"]
    others = [n for n in person["workers"] if n not in right]
    random.Random(f"{question['id']}/{attempt}").shuffle(others)
    if arm == "100, no lookalikes":
        others = [n for n in others if n not in similar]
    elif arm == "100, lookalikes":
        others.sort(key=lambda n: n not in similar)
    kept = {*right, *others[: size - len(right)]}
    return [n for n in person["workers"] if n in kept]


def filler(person: dict, listed: list[str]) -> str:
    """Lines that say nothing, as long as the workers they stand in for, to see what a long prompt does by itself."""
    rng, length = random.Random(person["person"]), sum(len(n) + 18 for n in person["workers"] if n not in listed)
    lines, size = [], 0
    while size < length:
        lines.append(f'<status text="{rng.choice(WHAT)} {rng.choice(WHERE)} {rng.choice(HOW)}" />')
        size += len(lines[-1]) + 1
    return "\n".join(lines)


WHAT = "Backup Cache Index Archive Session Storage Network Display Battery Memory Software Clock".split()
WHERE = "Primary Secondary Local Remote Upper Lower Inner Outer Eastern Western Central Reserve".split()
HOW = "Normal Ready Complete Idle Stable Verified Current Synced Healthy Running Refreshed Balanced".split()


def tasks(data: dict[str, dict], arms: list[str], tries: int, model: str) -> list[dict]:
    """One person at a time, because their questions share a conversation and the full list."""
    code, found = openpoke(), []
    for who, person in data.items():
        block = [(q, arm, n) for q in person["questions"] for arm in arms for n in range(1, tries + 1)]
        random.Random(f"order {who}").shuffle(block)
        longest = next((b for b in block if b[1] == str(SIZES[-1])), block[0])
        block.sort(key=lambda b: b is not longest)  # it goes first, so the others can reuse the full list
        for q, arm, n in block:
            listed = names(person, q, arm, n)
            given = {
                "text": q["text"],
                "moment": person["today"],
                "conversation": person["conversation"],
                "names": listed,
                "filler": filler(person, listed) if arm == "10, long prompt" else "",
                "same_list": len(listed) == len(person["workers"]),
            }
            found.append(
                {"key": f"{q['id']}/{arm}/{n}", "group": who, "input": given, "print": fingerprint(given, code, model)}
            )
    return found


def mark(right: list[str], listed: list[str], gave_to: list[str]) -> str:
    """A name that isn't on the list makes a new worker."""
    given = set(gave_to)
    if not given:
        return "no worker"
    if not right:  # a new topic
        return "wrong worker" if given & set(listed) else "right" if len(given) == 1 else "right plus extra"
    if given <= set(right):
        return "right"
    if given & set(right):
        return "right plus extra"
    return "wrong worker" if given & set(listed) else "duplicate"


def table(data: dict[str, dict], rows: dict[str, dict]) -> dict[str, dict[str, dict[str, list[str]]]]:
    """Outcomes by arm, then person, then question."""
    asked = {q["id"]: (who, q) for who, person in data.items() for q in person["questions"]}
    found: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for key, row in rows.items():
        question, arm, n = key.split("/")
        who, q = asked[question]
        found[arm][who][question].append(mark(q["right"], names(data[who], q, arm, int(n)), row["gave_to"]))
    return found


def share(people: dict[str, dict[str, list[str]]], outcome: str = "right") -> float:
    tries = [o == outcome for questions in people.values() for outcomes in questions.values() for o in outcomes]
    return sum(tries) / len(tries)


def change(before: dict, after: dict) -> tuple[float, float, float]:
    """The change in the share of right answers, and its 95% range from redrawing whole people."""
    people = []
    for who in sorted(before.keys() & after.keys()):
        both = before[who].keys() & after[who].keys()
        score = lambda arm: [sum(o == "right" for o in arm[who][q]) / len(arm[who][q]) for q in both]
        if both:
            people.append((sum(score(after)) - sum(score(before)), len(both)))
    if not people:
        raise ValueError("No question was asked both ways")
    mean = lambda drawn: sum(d for d, _ in drawn) / sum(n for _, n in drawn)
    rng = random.Random(0)
    draws = sorted(mean(rng.choices(people, k=len(people))) for _ in range(10_000))
    return mean(people), draws[250], draws[9749]


def show(found: dict, data: dict[str, dict]) -> None:
    kinds = {q["id"]: q["kind"] for person in data.values() for q in person["questions"]}
    only = lambda arm, kind: {
        who: {q: o for q, o in asked.items() if kinds[q] == kind} for who, asked in found[arm].items()
    }
    print(
        f"{'Workers':<20}{'Right':>7}{'Duplicate':>11}{'Wrong':>7}{'Extra':>7}{'None':>6}   {'Return':>7}{'New':>7}"
        f"{'Follow-up':>11}{'Tries':>7}"
    )
    for arm in (a for a in ARMS if a in found):
        print(
            f"{arm:<20}{share(found[arm]):>7.1%}{share(found[arm], 'duplicate'):>11.1%}"
            f"{share(found[arm], 'wrong worker'):>7.1%}{share(found[arm], 'right plus extra'):>7.1%}"
            f"{share(found[arm], 'no worker'):>6.1%}   "
            f"{share(only(arm, 'return')):>7.1%}{share(only(arm, 'new')):>7.1%}"
            f"{share(only(arm, 'follow-up')):>11.1%}"
            f"{sum(len(o) for asked in found[arm].values() for o in asked.values()):>7}"
        )
    for title, pairs in (("Main comparisons", MAIN), ("Why", WHY)):
        print(f"\n{title}: change in right answers, in points (95% range)")
        for before, after in pairs:
            if before in found and after in found:
                middle, low, high = change(found[before], found[after])
                print(f"  {before} → {after}: {100 * middle:+.1f} ({100 * low:+.1f} to {100 * high:+.1f})")


def tricks(data: dict[str, dict]) -> dict[str, float]:
    """How often simple rules would be right with every worker listed. If one did well, the test would be too easy."""
    words = lambda text: {w for w in re.findall(r"\w{3,}", text.casefold())}
    asked, guesses = 0, []
    score = {"always a new worker": 0, "always the latest worker": 0}
    for person in data.values():
        listed = {n: words(n) for n in person["workers"]}
        common = Counter(w for found in listed.values() for w in found)
        for q in person["questions"]:
            asked += 1
            score["always a new worker"] += not q["right"]
            score["always the latest worker"] += person["workers"][-1] in q["right"]
            text = words(q["text"])
            best, name = max((sum(1 / common[w] for w in found & text), n) for n, found in listed.items())
            guesses.append((best, name in q["right"], not q["right"]))
    # The least overlap that counts as a match is the one that does best on this very test, which flatters the rule.
    score["the worker that shares the most words"] = max(
        sum(hit if best >= least else new for best, hit, new in guesses) for least in {g[0] for g in guesses}
    )
    return {rule: n / asked for rule, n in score.items()}
