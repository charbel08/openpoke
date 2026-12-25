"""First handoffs on matched panels. Only visibility changes, never the dispatch registry."""

from __future__ import annotations

import csv
import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean

from evals.overload import memory, panels
from evals.overload.chart import curves
from evals.overload.jobs import fingerprint, openpoke
from evals.overload.models import TERMINAL_STOPS
from evals.overload.panels import ARMS as ARMS, SIZES as SIZES, names as names

KINDS = ("return", "new", "follow-up", "draft")
OUTCOMES = ("right", "duplicate", "wrong worker", "right plus extra", "no worker", *TERMINAL_STOPS)


def load(folder: Path) -> dict[str, dict]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))}


def write_table(path: Path, rows: list[dict]):
    with path.open("w", encoding="utf-8", newline="") as stream:
        if rows:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)


def tasks(data: dict[str, dict], arms: list[str], tries: int, model: str) -> list[dict]:
    """Keep paired attempts together by ID, while randomizing presentation order within person."""
    if tries < 1 or len(set(arms)) != len(arms) or not arms or set(arms) - set(ARMS):
        raise ValueError("Choose distinct known arms and at least one try")
    code, found = openpoke(), []
    for who, person in data.items():
        block = []
        for q in panels.questions(person):
            for arm in arms:
                if not panels.fits(q, arm) or panels.exclusion(person, q, arm):
                    continue
                for n in range(1, tries + 1):
                    given = panels.panel(person, q, arm, n)
                    if given is None:
                        raise ValueError(f"Unexpected missing panel for {q['id']} {arm}")
                    block.append(
                        {
                            "key": f"{q['id']}/{arm}/{n}",
                            "group": who,
                            "input": given,
                            "print": fingerprint(given, code, model),  # everything the answer depends on
                        }
                    )
        random.Random(f"order {who}").shuffle(block)
        # Warm the shared prefix once. Randomize which of the long trials goes first.
        first = next((t for t in block if t["input"]["same_list"]), None)
        block.sort(key=lambda t: t is not first)
        found.extend(block)
    if not found or len({t["key"] for t in found}) != len(found):
        raise ValueError("No eligible trials or duplicate question IDs")
    return found


def mark(right: list[str], registry: list[str], gave_to: list[str]) -> str:
    """An existing worker is still an existing worker when omitted from the prompt. A blank name is nobody, and next to
    another name it is one handoff too many."""
    given = set(gave_to)
    if not any(name.strip() for name in given):
        return "no worker"
    if not right:
        return "wrong worker" if given.intersection(registry) else "right" if len(given) == 1 else "right plus extra"
    if given <= set(right):
        return "right"
    if given & set(right):
        return "right plus extra"
    return "wrong worker" if given.intersection(registry) else "duplicate"


def table(data: dict[str, dict], rows: dict[str, dict]) -> dict:
    """arm -> person -> (question, attempt) -> outcome. Never renumber surviving attempts."""
    asked = {q["id"]: (who, q) for who, person in data.items() for q in panels.questions(person)}
    found = defaultdict(lambda: defaultdict(dict))
    for key, row in rows.items():
        question, arm, n = key.split("/")
        who, q = asked[question]
        stop = row.get("stop_reason")
        if stop is not None and (stop not in TERMINAL_STOPS or row["gave_to"]):
            raise ValueError(f"Invalid stopped trial: {key}")
        found[arm][who][question, int(n)] = stop or mark(q["right"], data[who]["workers"], row["gave_to"])
    return found


def share(people: dict, outcome: str = "right") -> float:
    return fmean(o == outcome for tries in people.values() for o in tries.values())


def _estimate(groups):
    """Mean of per-question differences. Resample whole people, including all their questions."""

    def mean(sample):
        return sum(d for d, _ in sample) / sum(n for _, n in sample)

    if not groups:
        raise ValueError("No shared question and attempt")
    if len(groups) == 1:
        return mean(groups), None, None
    rng = random.Random(0)
    draws = sorted(mean(rng.choices(groups, k=len(groups))) for _ in range(10_000))
    return mean(groups), draws[250], draws[9749]


def _paired(arms, weights):
    grouped, pairs = [], 0
    for who in sorted(set.intersection(*(set(arm) for arm in arms))):
        both = set.intersection(*(set(arm[who]) for arm in arms))
        differences = defaultdict(list)
        for key in sorted(both):
            differences[key[0]].append(
                sum(w * (arm[who][key] == "right") for arm, w in zip(arms, weights, strict=True))
            )
        if differences:
            grouped.append((sum(fmean(v) for v in differences.values()), len(differences)))
            pairs += len(both)
    return grouped, pairs


def change(before, after):
    return _estimate(_paired([before, after], [-1, 1])[0])


def comparisons(kind):
    """Positive is an increase in correctness. A on old returns is the primary comparison."""
    for left, right in (("10", "1000"), ("10", "100"), ("100", "1000")):
        yield "A", f"{right} minus {left}", (left, right), (-1, 1)
    for padded in panels.B:
        yield "B", f"{padded} minus short", ("10", padded), (-1, 1)
        yield "B", f"full minus {padded}", (padded, "1000"), (-1, 1)
    if kind == "follow-up":
        shown, hidden, masked_shown, masked_hidden = panels.C
        yield "C", "history benefit when shown", (shown, masked_shown), (1, -1)
        yield "C", "history benefit when hidden", (hidden, masked_hidden), (1, -1)
        yield "C", "history benefit when hidden minus shown", panels.C, (-1, 1, 1, -1)
        for size, (both, chat, listed, neither) in panels.MIXED.items():
            yield "D", f"{size}: chat benefit when listed", (listed, both), (-1, 1)
            yield "D", f"{size}: chat benefit when not listed", (neither, chat), (-1, 1)
            yield "D", f"{size}: list benefit with the task in the chat", (chat, both), (-1, 1)
            yield "D", f"{size}: list benefit without it", (neither, listed), (-1, 1)
            yield "D", f"{size}: how far one replaces the other", (both, chat, listed, neither), (-1, 1, 1, -1)
        for few, many in zip(*panels.MIXED.values()):
            yield "D", f"{many} minus 10", (few, many), (-1, 1)
    if kind == "draft":
        yield "D", "same message, 1000 minus 10", panels.SAME, (-1, 1)


def _splits(found: dict, data: dict, source: str) -> list[dict]:
    """The mixed lists again, by where the right worker stood and by how long ago the chat last heard from it."""
    later = {}
    for person in data.values():
        for q in person["questions"]:
            if not panels.exclusion(person, q, panels.MIXED["10"][0]):
                later[q["id"]] = memory.newer(person, q["right"][0])
    groups = defaultdict(list)
    for arm in (a for arms in panels.MIXED.values() for a in arms if a in found):
        for trials in found[arm].values():
            for (question, n), outcome in trials.items():
                groups[arm, "position", ("start", "middle", "end")[n - 1]].append(outcome == "right")
                age = "10 or more" if later[question] >= 10 else "under 10"
                groups[arm, "newer reports in the chat", age].append(outcome == "right")
    return [
        dict(source=source, arm=arm, by=by, group=group, trials=len(hits), accuracy=fmean(hits))
        for (arm, by, group), hits in sorted(groups.items())
    ]


def report(found: dict, data: dict, folder: Path, source: str):
    """Only report a verified, complete plan. Never combine new tasks and existing owners."""
    kinds = {q["id"]: q["kind"] for p in data.values() for q in panels.questions(p)}
    rows, effects = [], []
    for kind in KINDS:
        groups = {}
        for arm in ARMS:
            if arm not in found:
                continue
            group = {}
            for who, results in found[arm].items():
                subset = {key: value for key, value in results.items() if kinds[key[0]] == kind}
                if subset:
                    group[who] = subset
            if not group:
                continue
            groups[arm] = group
            counts = Counter(o for trials in group.values() for o in trials.values())
            rows.append(
                dict(
                    source=source,
                    kind=kind,
                    arm=arm,
                    people=len(group),
                    questions=sum(len({q for q, _ in t}) for t in group.values()),
                    trials=counts.total(),
                    accuracy=share(group),
                    **{o.replace(" ", "_"): counts[o] for o in OUTCOMES},
                )
            )
        for experiment, label, terms, weights in comparisons(kind):
            if not set(terms) <= groups.keys():
                continue
            grouped, pairs = _paired([groups[a] for a in terms], weights)
            if not pairs:
                continue
            effect, low, high = _estimate(grouped)
            effects.append(
                dict(
                    source=source,
                    kind=kind,
                    experiment=experiment,
                    contrast=label,
                    primary=kind == "return" and terms == ("10", "1000"),
                    people=len(grouped),
                    questions=sum(n for _, n in grouped),
                    pairs=pairs,
                    change=effect,
                    low=low,
                    high=high,
                )
            )
    folder.mkdir(parents=True, exist_ok=True)
    write_table(folder / "results.csv", rows)
    write_table(folder / "effects.csv", effects)
    if splits := _splits(found, data, source):
        write_table(folder / "memory.csv", splits)
    if plot := curves(rows, source):
        (folder / "curves.svg").write_text(plot, encoding="utf-8")
    print(source)
    print(f"{'Task':<12} {'Workers':<22} {'Correct':>8} {'Trials':>6}")
    for row in rows:
        print(f"{row['kind']:<12} {row['arm']:<22} {row['accuracy']:>8.1%} {row['trials']:>6}")
    for effect in effects:
        if effect["primary"]:
            ci = (
                "one person, no interval"
                if effect["low"] is None
                else f"95% interval {effect['low'] * 100:+.1f} to {effect['high'] * 100:+.1f}"
            )
            print(f"Returning tasks, 1,000 minus 10 workers  {effect['change'] * 100:+.1f} points ({ci})")
    print(folder)
    return rows, effects


def tricks(data: dict[str, dict]) -> dict[str, float]:
    """Fixed rules for a first sanity check after building a cohort. Never tune a cutoff on test labels."""

    def words(text):
        return set(re.findall(r"\w{3,}", text.casefold()))

    asked = 0
    score = {"always a new worker": 0, "always the latest worker": 0, "the worker that shares the most words": 0}
    for person in data.values():
        listed = {n: words(n) for n in person["workers"]}
        common = Counter(w for found in listed.values() for w in found)
        for q in person["questions"]:
            asked += 1
            score["always a new worker"] += not q["right"]
            score["always the latest worker"] += person["workers"][-1] in q["right"]
            text = words(q["text"])
            best, name = max((sum(1 / common[w] for w in sorted(found & text)), n) for n, found in listed.items())
            score["the worker that shares the most words"] += name in q["right"] if best > 0 else not q["right"]
    return {rule: n / asked for rule, n in score.items()}
