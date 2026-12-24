"""Marks which worker Poke chose, and compares a changed OpenPoke with the original. Makes no AI calls.

    python -m evals.score              the original, from the saved answers
    python -m evals.score shortlist    evals/results/shortlist.jsonl against the original
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from typing import Any, Dict, Iterable, List, Set, Tuple

from evals.cases import DATA, SIZES, Message, SavedChat

RESULTS = Path(__file__).parent / "results"
RIGHT, DUPLICATE, WRONG, NOBODY, EXTRA = "right", "duplicate", "wrong", "no worker", "right + extra"
MISPLACED = (DUPLICATE, WRONG)

Try = Tuple[str, Any, int]  # message, workers listed, attempt


def mark(message: Message, workers: Iterable[str], gave_to: Iterable[str]) -> str:
    """`workers` are all that exist, shown to Poke or not. OpenPoke creates a worker for any other name."""

    names = set(gave_to)
    created, existing = names - set(workers), names & set(workers)
    if not names:
        return NOBODY
    if not message.right:  # a new topic, so one new worker is right
        return WRONG if not created else RIGHT if len(names) == 1 else EXTRA
    if names & set(message.right):
        return RIGHT if names <= set(message.right) else EXTRA
    return WRONG if existing else DUPLICATE


def mark_all(chat: SavedChat, answers: List[Dict[str, Any]]) -> Dict[Try, str]:
    messages = {m.id: m for m in chat.messages}
    marks = {}
    for a in answers:
        message = messages[a["message"]]
        workers = chat.workers_for(message, a["listed"], a["try"])
        marks[message.id, a["listed"], a["try"]] = mark(message, workers, a["gave_to"])
    return marks


def read_answers(path: Path) -> List[Dict[str, Any]]:
    """Every line of a results file, including calls that failed: those have an `error` and no `gave_to`."""

    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def compare(chat: SavedChat, before: Dict[Any, str], after: Dict[Any, str], outcomes: Tuple[str, ...]) -> str:
    """How much more often `after` ends in one of these outcomes, over the tries both have.

    The interval resamples whole topics, because messages about one topic tend to succeed or fail together.
    """

    topics = {m.id: m.topic for m in chat.messages}
    gaps = defaultdict(list)
    for key in before.keys() & after.keys():
        gaps[key[0]].append(100 * ((after[key] in outcomes) - (before[key] in outcomes)))
    by_topic = defaultdict(list)
    for message in sorted(gaps):
        by_topic[topics[message]].append(mean(gaps[message]))
    groups, rng = list(by_topic.values()), random.Random(0)
    each = [gap for group in groups for gap in group]
    draws = sorted(mean(gap for group in rng.choices(groups, k=len(groups)) for gap in group) for _ in range(10_000))
    return (f"{mean(each):+.0f} points (95% interval {draws[250]:+.0f} to {draws[9749]:+.0f}); "
            f"up on {sum(g > 0 for g in each)} messages, down on {sum(g < 0 for g in each)}, "
            f"same on {sum(g == 0 for g in each)}")


def at(marks: Dict[Try, str], size: Any, messages: Set[str]) -> Dict[Any, str]:
    return {(m, attempt): mark for (m, listed, attempt), mark in marks.items() if listed == size and m in messages}


def table(title: str, marks: Dict[Try, str], returning: Set[str], new: Set[str]) -> List[str]:
    lines, starts = [f"{title:<14}{'Right':>6}{'Misplaced':>11}  ="], []
    for size in SIZES:
        if back := at(marks, size, returning):
            count, total = Counter(back.values()), len(back)
            right, misplaced = count[RIGHT] / total, sum(count[m] for m in MISPLACED) / total
            each = ", ".join(f"{count[m]} {m}" for m in (DUPLICATE, WRONG, NOBODY, EXTRA))
            lines.append(f"{size!s:>4} workers  {right:>6.0%}{misplaced:>11.0%}  {each}, of {total}")
        if first := at(marks, size, new):
            starts.append(f"{Counter(first.values())[RIGHT]} of {len(first)} with {size} listed")
    return [*lines, f"New topics given one new worker: {', '.join(starts)}"]


def report(chat: SavedChat, name: str = "") -> str:
    returning = {m.id for m in chat.messages if m.right}
    new = {m.id for m in chat.messages} - returning
    original = mark_all(chat, json.loads((DATA / "baseline.json").read_text()))
    lines = table("Original", original, returning, new)
    if not name:
        growth = compare(chat, at(original, 10, returning), at(original, "all", returning), MISPLACED)
        return "\n".join([*lines, "", f"Misplaced, from 10 workers to all: {growth}"])

    rows = read_answers(RESULTS / f"{name}.jsonl")
    answers = [r for r in rows if "error" not in r]
    if not answers:
        raise SystemExit(f"There are no answers in evals/results/{name}.jsonl yet.")
    changed = mark_all(chat, answers)
    lines += ["", *table(name, changed, returning, new), ""]
    for size in SIZES:
        before, after = at(original, size, returning), at(changed, size, returning)
        if after:
            lines += [f"{name} against the original, {size} workers",
                      f"  Right:     {compare(chat, before, after, (RIGHT,))}",
                      f"  Misplaced: {compare(chat, before, after, MISPLACED)}"]
            if missing := len(before) - len(after):
                lines.append(f"  NOT FINISHED: {missing} answers are missing, and the comparison leaves them out.")
    return "\n".join([*lines, "", f"{len(answers)} answers cost ${sum(r['cost'] for r in rows):.2f}."])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("name", nargs="?", default="", help="the results to compare with the original")
    with TemporaryDirectory() as folder:
        print(report(SavedChat(Path(folder)), parser.parse_args().name))
