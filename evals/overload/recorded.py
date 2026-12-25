"""The main test: PR #1's recorded messages, with each list of workers padded to as many as 1,000."""

from __future__ import annotations

import hashlib
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from statistics import fmean
from time import perf_counter

from evals.overload import history
from evals.overload.experiment import DUPLICATE, EXTRA, NOBODY, RIGHT, WRONG
from evals.overload.generator import Worker, neutral_pool
from evals.overload.padding import render
from evals.overload.protocol import write_table
from evals.overload.ranking import METHODS as RANKERS, hit_at, scores

SIZES = (0, 250, 500, 1000)  # 0 keeps the list exactly as recorded
METHODS = ("full", *RANKERS)


@dataclass(frozen=True)
class Recorded:
    query: str
    conversation: str
    at: str
    right: tuple[str, ...]
    workers: tuple[Worker, ...]


@lru_cache(maxsize=1)
def _turns(root: str) -> dict[str, tuple[str, history.Turn]]:
    returning, followups = history.load(Path(root))
    return {t.id: (kind, t) for kind, turns in (("returning", returning), ("follow-up", followups)) for t in turns}


def plan(config: dict) -> list[dict]:
    """Each seed draws other extra workers. A message faces the same ones whichever names are shown."""
    turns = _turns(config["pr1"])
    if unknown := set(config["cases"]) - turns.keys():
        raise ValueError(f"Unknown recorded message {sorted(unknown)}")
    tasks = []
    for repeat in range(config["repeats"]):
        for i, seed in enumerate(config["seeds"]):
            for kind, turn in turns.values():
                if config["cases"] and turn.id not in config["cases"]:
                    continue
                attempt = repeat * len(config["seeds"]) + i + 1
                block = [{"message": turn.id, "listed": f"{size or 'recorded'}/{method}", "try": attempt,
                          "split": "recorded", "seed": seed, "repeat": repeat + 1, "size": size, "method": method,
                          "kind": kind, "topic": turn.topic, "top_k": config["top_k"], "pr1": config["pr1"]}
                         for size in config["sizes"] for method in config["methods"]
                         # PR #1 already paid to try the shorter lists on the workers as recorded.
                         if size or method == "full" or config["mode"] == "offline"]
                if config["mode"] == "live":  # so that no list or method always goes first
                    random.Random(f"{turn.id}/{attempt}").shuffle(block)
                tasks.extend(block)
    return tasks


@lru_cache(maxsize=8)
def _roster(root: str, message: str, seed: int, size: int) -> dict[str, list[tuple[str, str]]]:
    turn = _turns(root)[message][1]
    if not size:
        return turn.requests
    pool = [w for part in "ab" for w in neutral_pool(f"recorded/{message}/{part}", seed)]
    return history.padded_roster(turn, seed, size, pool)


def prepare(task: dict, *, timed: bool = False) -> tuple[dict, Recorded, list[str], str]:
    turn = _turns(task["pr1"])[task["message"]][1]
    requests = _roster(task["pr1"], task["message"], task["seed"], task["size"])
    names, chance = list(requests), 1.0
    started = perf_counter()
    if task["method"] != "full":
        ranking = scores(task["method"], turn.query, requests, history=turn.conversation)
        chance = hit_at(ranking, turn.right, task["top_k"])
        random.Random(f"ties/{turn.id}/{task['seed']}").shuffle(names)
        names = sorted(names, key=ranking.__getitem__, reverse=True)[:task["top_k"]]
    body = render(names)
    row = {key: value for key, value in task.items() if key != "pr1"}
    if timed:
        row["selection_ms"] = round((perf_counter() - started) * 1000, 3)
    row.update(right=turn.right, workers=len(requests), hit=int(not set(turn.right).isdisjoint(names)),
               expected_hit=chance, roster_chars=len(body), history_chars=len(turn.conversation),
               prompt_id=hashlib.sha256("\0".join([turn.conversation, turn.query, body]).encode()).hexdigest()[:16])
    workers = tuple(Worker(name, *log[-1]) for name, log in requests.items())
    return row, Recorded(turn.query, turn.conversation, turn.at, turn.right, workers), names, body


def mark(right, workers, gave_to) -> str:
    """PR #1's rule. `workers` are all that exist, shown or not. Any other name creates a new worker."""
    given = set(gave_to)
    if not given:
        return NOBODY
    if given <= set(right):
        return RIGHT
    if given & set(right):
        return EXTRA
    return WRONG if given & set(workers) else DUPLICATE


def grade(task: dict, row: dict) -> dict:
    expected, world, _, _ = prepare(task)
    if row["prompt_id"] != expected["prompt_id"]:
        raise ValueError(f"{task['message']} at {task['listed']} was asked with a different prompt")
    result = mark(world.right, [w.name for w in world.workers], row["gave_to"])
    return {**row, "mark": result, "correct": int(result == RIGHT)}


def _comparisons(sizes, methods):
    """Decided before any run. First what a longer list does, then whether a shorter one helps."""
    if "full" in methods:
        if 0 in sizes:
            yield from (((0, "full"), (size, "full")) for size in sizes if size)
        yield from (((size, "full"), (size, method)) for size in sizes for method in methods if method != "full")


def _name(size, method):
    return f"{size or 'recorded'}/{method}"


def report(folder: Path, rows: list[dict], config: dict) -> None:
    """Every message counts equally. Intervals redraw whole topics, as in PR #1."""
    live = config["mode"] == "live"
    metric = "correct" if live else "hit"
    results, changes = [], []
    for kind in ("all", "returning", "follow-up"):
        arms = defaultdict(dict)
        for row in rows:
            if kind in ("all", row["kind"]):
                arms[row["size"], row["method"]][row["message"], row["try"]] = row
        done = {arm: {key: r for key, r in tries.items() if "error" not in r} for arm, tries in arms.items()}
        for (size, method), tries in done.items():
            marks = Counter(r.get("mark") for r in tries.values())
            results.append(dict(
                messages=kind, workers=size or "recorded", method=method, planned=len(arms[size, method]),
                done=len(tries), score=fmean(r[metric] for r in tries.values()) if tries else None,
                **({m.replace(" ", "_"): marks[m] for m in (RIGHT, DUPLICATE, WRONG, NOBODY, EXTRA)} if live else {})))
        for before, after in _comparisons(config["sizes"], config["methods"]):
            if after not in arms:
                continue
            pairs = done.get(before, {}).keys() & done.get(after, {}).keys()
            topics = defaultdict(list)
            for key in sorted(pairs):
                topics[done[after][key]["topic"]].append(done[after][key][metric] - done[before][key][metric])
            low, high = history._interval([(sum(t), len(t)) for t in topics.values()])
            changes.append(dict(messages=kind, before=_name(*before), after=_name(*after), pairs=len(pairs),
                                planned=len(arms[before]), topics=len(topics), low=low, high=high,
                                change=fmean(x for t in topics.values() for x in t) if topics else None))
    results.sort(key=lambda r: ("all returning follow-up".split().index(r["messages"]),
                                config["methods"].index(r["method"])))
    write_table(folder / "results.csv", results)
    if changes:
        write_table(folder / "changes.csv", changes)

    complete = sum("error" not in r for r in rows)
    print(f"{complete}/{len(rows)} done · " + ("Poke's choice was right" if live else "a right worker is shown, no model"))
    print(f"{'Messages':<12}{'Shown':<14}" + "".join(f"{size or 'recorded':>10}" for size in config["sizes"]))
    scores_ = {(r["messages"], r["method"], r["workers"]): r["score"] for r in results}
    for kind in ("all", "returning", "follow-up"):
        for method in config["methods"]:
            values = [scores_.get((kind, method, size or "recorded")) for size in config["sizes"]]
            print(f"{kind:<12}{method:<14}" + "".join(f"{'—' if v is None else format(v, '.1%'):>10}" for v in values))
    for c in changes:
        if c["messages"] == "all" and c["low"] is not None:
            print(f"{c['before']} → {c['after']}: {100 * c['change']:+.1f} points ({100 * c['low']:+.1f} to {100 * c['high']:+.1f})")
    if complete < len(rows):
        print("INCOMPLETE. These are the tries done so far.")
