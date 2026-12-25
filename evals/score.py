"""Marks which worker Poke chose, and compares a changed OpenPoke with the original. Makes no AI calls.

    python -m evals.score              the original, from the saved answers
    python -m evals.score shortlist --against full    compare matched runs of the same replay
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from typing import Any, Dict, Iterable, List, Set, Tuple

from evals.cases import BASELINE_MODEL, DATA, LEGACY, SIZES, TRIES, Message, SavedChat
from evals.labels import DIRECT, REUSE

RESULTS = Path(__file__).parent / "results"
RIGHT, DUPLICATE, WRONG, NOBODY, EXTRA = "right", "duplicate", "wrong", "no worker", "right + extra"
MISPLACED = (DUPLICATE, WRONG)
ALLOWED = "allowed reuse"
USER = "robin.hale@halemail.example"  # in most requests, so it says nothing about the task
_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

Try = Tuple[str, Any, int]  # message, workers listed, attempt


def mark(message: Message, workers: Iterable[str], gave_to: Iterable[str], allowed=()) -> str:
    """`workers` are all that exist, shown to Poke or not. OpenPoke creates a worker for any other name."""

    names, workers = set(gave_to), set(workers)
    created, existing = names - workers, names & workers
    if not names:
        return NOBODY
    if not message.right:
        if existing & set(allowed):
            return ALLOWED if len(names) == 1 else EXTRA
        return WRONG if not created else RIGHT if len(names) == 1 else EXTRA
    if names & set(message.right):
        return RIGHT if names <= set(message.right) else EXTRA
    return WRONG if existing else DUPLICATE


def mark_all(chat: SavedChat, answers: List[Dict[str, Any]]) -> Dict[Try, str]:
    messages = {size: {m.id: m for m in chat.messages_for(size)} for size in {a["listed"] for a in answers}}
    marks = {}
    for a in answers:
        message = messages[a["listed"]][a["message"]]
        workers = chat.workers_for(message, a["listed"], a["try"])
        allowed = () if a["listed"] in LEGACY else REUSE.get(message.id, ())
        marks[message.id, a["listed"], a["try"]] = mark(message, workers, a["gave_to"], allowed)
    return marks


def read_answers(path: Path) -> List[Dict[str, Any]]:
    """Every line of a results file, including calls that failed: those have an `error` and no `gave_to`."""

    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def compare(chat: SavedChat, before: Dict[Any, str], after: Dict[Any, str], outcomes: Tuple[str, ...]) -> str:
    """How much more often `after` ends in one of these outcomes, over the tries both have.

    The interval resamples whole topics, because messages about one topic tend to succeed or fail together.
    """

    topics = {m.id: m.topic for m in chat.messages}
    for size in ("followups", "holdout"):
        if any(key[0] not in topics for key in before.keys() & after.keys()):
            topics.update({m.id: m.topic for m in chat.messages_for(size)})
    gaps = defaultdict(list)
    for key in before.keys() & after.keys():
        gaps[key[0]].append(100 * ((after[key] in outcomes) - (before[key] in outcomes)))
    by_topic = defaultdict(list)
    for message in sorted(gaps):
        by_topic[topics[message]].append(mean(gaps[message]))
    groups, rng = list(by_topic.values()), random.Random(0)
    each = [gap for group in groups for gap in group]
    if len(groups) < 2:
        return f"{mean(each):+.1f} points (one topic, no interval)" if each else "no matching tries"
    draws = sorted(mean(gap for group in rng.choices(groups, k=len(groups)) for gap in group) for _ in range(10_000))
    return (f"{mean(each):+.1f} points (95% interval {draws[250]:+.1f} to {draws[9749]:+.1f}); "
            f"up on {sum(g > 0 for g in each)} messages, down on {sum(g < 0 for g in each)}, "
            f"same on {sum(g == 0 for g in each)}")


def at(marks: Dict[Try, str], size: Any, messages: Set[str]) -> Dict[Any, str]:
    return {(m, attempt): mark for (m, listed, attempt), mark in marks.items() if listed == size and m in messages}


def routing_summary(chat, marks, size):
    """Report required handoffs separately from cases that permit a direct answer."""
    messages = chat.messages_for(size)
    optional = DIRECT if size not in LEGACY else set()
    required = {m.id for m in messages if m.right and m.id not in optional}
    new = {m.id for m in messages if not m.right}
    back = at(marks, size, required)
    direct = at(marks, size, optional)
    first = at(marks, size, new)
    total = len(back) + len(direct) + len(first)
    expected = sum(len(TRIES) if m.right else 1 for m in messages)
    lines = [f"{size}  {total}/{expected} tries" + ("  INCOMPLETE" if total != expected else "")]
    if back:
        count, n = Counter(back.values()), len(back)
        misplaced = sum(count[m] for m in MISPLACED)
        group = "Returns" if size in LEGACY else "Required returns"
        lines.append(f"  {group} ({n})  right {count[RIGHT]/n:.1%}, misplaced {misplaced/n:.1%} "
                     f"({count[DUPLICATE]} duplicate, {count[WRONG]} wrong), "
                     f"{count[NOBODY]} no worker, {count[EXTRA]} right + extra")
        alone = [mark for (mid, _), mark in back.items() if mid in one_owner(messages)]
        if size not in LEGACY and alone:
            lines.append(f"  One accepted worker ({len(alone)})  right {alone.count(RIGHT)/len(alone):.1%}, "
                         f"misplaced {sum(m in MISPLACED for m in alone)/len(alone):.1%}")
    if direct:
        count = Counter(direct.values())
        lines.append(f"  Direct answer permitted ({len(direct)})  {count[NOBODY]} no worker (reply ungraded), "
                     f"{count[RIGHT]} right, {count[DUPLICATE] + count[WRONG]} misplaced, {count[EXTRA]} extra")
    if first:
        count = Counter(first.values())
        lines.append(f"  New topics ({len(first)})  {count[RIGHT]} created, {count[ALLOWED]} allowed reuse, "
                     f"{count[WRONG]} false reuse ({count[WRONG]/len(first):.1%}), "
                     f"{count[NOBODY]} no worker, {count[EXTRA]} extra")
    return lines, back


def one_owner(messages) -> Set[str]:
    return {m.id for m in messages if len(m.right) == 1}


def replayed(marks: Dict[Try, str]) -> Dict[Any, str]:
    """Every graded try from the chat and its follow-ups. Messages Poke may answer itself are left out."""
    return {(m, attempt): mark for (m, size, attempt), mark in marks.items()
            if size in ("chronological", "followups") and m not in DIRECT}


def overall(marks: Dict[Any, str]) -> str:
    """How often Poke did the right thing. Each message counts once, however many tries it had."""
    tries = defaultdict(list)
    for (message, _), result in marks.items():
        tries[message].append(result in (RIGHT, ALLOWED))
    return f"Overall ({len(tries)} messages)  right choice {mean(mean(t) for t in tries.values()):.1%}"


def informed_duplicates(chat, size, rows, back):
    """A new worker can still get the right context. Count those told of a contact the right worker was given."""
    messages = {m.id: m for m in chat.messages_for(size)}
    duplicates = [r for r in rows if back.get((r["message"], r["try"])) == DUPLICATE and "instructions" in r]
    informed = 0
    for r in duplicates:
        m = messages[r["message"]]
        requests = chat.requests_for(m, size, r["try"])
        known = {a for owner in m.right for _, body in requests[owner] for a in _ADDRESS.findall(body)} - {USER}
        informed += bool(known.intersection(_ADDRESS.findall(" ".join(r["instructions"]))))
    return [f"  {informed} of {len(duplicates)} duplicates were told of a contact the right worker had been given"
            ] if duplicates else []


def performance(chat, size, rows):
    """Per completed try. All charges, including failed calls, are summed separately."""
    if not rows or "latency_ms" not in rows[0]:
        return []
    latency = sorted(r["latency_ms"] for r in rows)
    p95 = latency[math.ceil(0.95 * len(rows)) - 1]
    lines = [f"  p95 {p95:.0f} ms, mean cost ${mean(r['cost'] for r in rows):.5f} per completed try"]
    if all("shown" in r for r in rows):
        required = {m.id: set(m.right) for m in chat.messages_for(size)
                    if m.right and (size in LEGACY or m.id not in DIRECT)}
        returns = [r for r in rows if r["message"] in required]
        visible = [r for r in returns if required[r["message"]].intersection(r["shown"])]
        if returns:
            right = sum(bool(r["gave_to"]) and set(r["gave_to"]) <= required[r["message"]] for r in visible)
            lines.append(f"  Owner shown on {len(visible)}/{len(returns)} returns, "
                         f"right on {right}/{len(visible)} when shown" if visible else
                         f"  Owner shown on 0/{len(returns)} returns")
        lines.append(f"  Mean roster {mean(len(r['shown']) for r in rows):.1f} names, "
                     f"{mean(r['roster_chars'] for r in rows):.0f} chars, "
                     f"{mean(r['roster_lexical_tokens'] for r in rows):.0f} lexical tokens")
    if all(r.get("prompt_tokens") is not None for r in rows):
        lines.append(f"  Mean provider prompt tokens across all calls per try {mean(r['prompt_tokens'] for r in rows):.0f}")
    return lines


def _load(chat, name):
    rows = read_answers(RESULTS / f"{name}.jsonl")
    if not rows:
        raise SystemExit(f"No rows in evals/results/{name}.jsonl.")
    if len({r.get("version") for r in rows}) != 1 or any(r.get("fixture") != chat.fingerprint(r["listed"]) for r in rows):
        raise SystemExit(f"{name} is incompatible: Poke was given something else then. Use the checkout that made it.")
    return rows


def report(chat: SavedChat, name: str = "", against: str = "") -> str:
    if not name:
        if against:
            raise SystemExit("--against needs a run name.")
        original = mark_all(chat, json.loads((DATA / "baseline.json").read_text()))
        lines = ["Legacy stress test (synthetic history, original labels)"]
        for size in LEGACY:
            lines.extend(routing_summary(chat, original, size)[0])
        returning = {m.id for m in chat.messages if m.right}
        growth = compare(chat, at(original, 10, returning), at(original, "all", returning), MISPLACED)
        return "\n".join([*lines, "", f"Misplaced, from 10 workers to all: {growth}"])

    rows = _load(chat, name)
    answers = [r for r in rows if "error" not in r]
    changed = mark_all(chat, answers)
    reference = {}
    if against:
        other = _load(chat, against)
        if other[0]["model"] != rows[0]["model"]:
            raise SystemExit("Use the same model for paired routing comparisons.")
        reference = mark_all(chat, [r for r in other if "error" not in r])
    elif rows[0]["model"] == BASELINE_MODEL and any(r["listed"] in LEGACY for r in rows):
        reference = mark_all(chat, json.loads((DATA / "baseline.json").read_text()))
    first = rows[0]
    method = first["method"]
    label = method if method == "server" else f"{method} top {first['top_k']}"
    lines = [f"{name} ({first['model']}, {label})"]
    matched = {}
    for size in SIZES:
        if any(r["listed"] == size for r in rows):
            summary, back = routing_summary(chat, changed, size)
            here = [r for r in answers if r["listed"] == size]
            lines += summary + informed_duplicates(chat, size, here, back) + performance(chat, size, here)
            matched[size] = back
            if against or (size in LEGACY and reference):
                before = routing_summary(chat, reference, size)[1]
                lines.extend(paired(before, back, chat, f"{name} vs {against or 'legacy'}"))
    if {"chronological", "followups"} <= matched.keys():
        graded = replayed(changed)
        lines.append(overall(graded))
        if before := replayed(reference) if against else {}:
            lines.append(f"  {name} vs {against}  {compare(chat, before, graded, (RIGHT, ALLOWED))}")
    for small, large in (("stress10", "stress50"), ("stress50", "stressall"), ("stress10", "stressall")):
        if small in matched and large in matched:
            lines.extend(paired(matched[small], matched[large], chat, f"{large} vs {small}"))
    if "stress10" in matched and "stressall" in matched:
        alone = one_owner(chat.messages_for("stressall"))
        few, every = ({k: v for k, v in matched[s].items() if k[0] in alone} for s in ("stress10", "stressall"))
        lines.extend(paired(few, every, chat, "stressall vs stress10, one accepted worker"))
    lines.append(f"{len(answers)} answers, {len(rows)-len(answers)} errors, ${sum(r['cost'] for r in rows):.5f} charged")
    if unknown := sum(r.get("unknown_cost", 0) for r in rows):
        lines.append(f"Calls without a reported charge may have cost up to ${unknown:.5f} more.")
    return "\n".join(lines)


def paired(before, after, chat, title):
    n = len(before.keys() & after.keys())
    if not n:
        return [f"  {title}  no matching return tries"]
    return [f"  {title}  paired returns {n} (reference {len(before)}, run {len(after)})",
            f"    Right:     {compare(chat, before, after, (RIGHT,))}",
            f"    Misplaced: {compare(chat, before, after, MISPLACED)}"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("name", nargs="?", default="", help="the results file to score")
    parser.add_argument("--against", default="", help="another run with the same replay conditions")
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        print(report(SavedChat(Path(folder)), args.name, args.against))
