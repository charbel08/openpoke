"""How routing changes as the same requests face progressively larger rosters."""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from statistics import fmean


def _case_means(values: dict[tuple[str, int], float]) -> list[float]:
    """A case counts once, even when some of its repeated attempts are missing."""
    grouped = defaultdict(list)
    for (message, attempt), value in sorted(values.items()):
        grouped[message].append(value)
    return [fmean(v) for v in grouped.values()]


def _interval(changes: list[float]) -> tuple[float | None, float | None]:
    """Pointwise 95% paired percentile bootstrap over independent cases."""
    if len(changes) < 2:
        return None, None
    if min(changes) == max(changes):
        return changes[0], changes[0]
    rng = random.Random(0)
    draws = sorted(fmean(rng.choices(changes, k=len(changes))) for _ in range(5000))
    return draws[125], draws[-126]


def _diagnostics(rows: list[dict], live: bool, kind: str) -> dict:
    """Counts and timings use completed trials. Avoid averaging partially recorded fields."""
    stats = {}
    for key in ("cost", "selection_ms", "latency_ms", "prompt_tokens", "roster_chars", "roster_units",
                "visible", "hard_visible"):
        values = [r[key] for r in rows if r.get(key) is not None]
        available = bool(values) and len(values) == len(rows)
        stats[key] = fmean(values) if available else None
        if key == "latency_ms":
            stats["p95_latency_ms"] = sorted(values)[math.ceil(.95 * len(values)) - 1] if available else None

    counts = Counter(r.get("mark") for r in rows)
    for key, mark in (("right", "right"), ("duplicate", "duplicate"), ("wrong", "wrong"),
                      ("no_worker", "no worker"), ("extra", "right + extra")):
        stats[key] = counts[mark] if live and None not in counts else None

    # Only an observed binary hit indicates whether the owner was actually shown.
    stats.update(shown=None, correct_when_shown=None)
    if live and kind == "return" and all(r.get("hit") in (0, 1) for r in rows):
        visible = [r["correct"] for r in rows if r["hit"]]
        stats.update(shown=len(visible), correct_when_shown=fmean(visible) if visible else None)
    return stats


def _paired(reference, current, metric):
    keys = reference.keys() & current.keys()
    changes = _case_means({key: reference[key][metric] - current[key][metric] for key in keys})
    same = sum(reference[key]["prompt_id"] == current[key]["prompt_id"] for key in keys
               if "prompt_id" in reference[key] and "prompt_id" in current[key])
    low, high = _interval(changes)
    return {"pairs": len(keys), "paired_cases": len(changes), "same_inputs": same,
            "drop": fmean(changes) if changes else None, "low": low, "high": high}


def _group(rows, metric):
    """Group a complete plan, retaining failed trials in the expected counts."""
    if metric not in {"hit", "correct"}:
        raise ValueError("metric must be hit or correct")
    groups = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        if metric == "hit" and row["kind"] == "new":
            continue
        size, key = row["size"], (row["message"], row["try"])
        trials = groups[row["method"], row["condition"], row["kind"]][size]
        if key in trials:
            raise ValueError(f"duplicate trial at size {size}: {key}")
        if "error" not in row and not 0 <= row[metric] <= 1:
            raise ValueError(f"{metric} must be between 0 and 1")
        trials[key] = row
    return groups


def _valid(trials):
    return {key: row for key, row in trials.items() if "error" not in row}


def _score(trials, metric):
    return fmean(_case_means({key: row[metric] for key, row in trials.items()})) if trials else None


def summarize(rows: list[dict], sizes: list[int], metric: str) -> list[dict]:
    """Return flat records with scores and changes in fractions, not percentage points.

    Provide one row per planned trial, including errors for unattempted trials.
    Score uses available cases at N. Drop is reference minus current on matched
    (message, try) pairs, averaged within message first. Their denominators can
    differ for incomplete panels. C90 stops at the first failing sampled size.
    """
    if not sizes or len(set(sizes)) != len(sizes) or min(sizes) < 1:
        raise ValueError("use distinct positive roster sizes")
    sizes = sorted(sizes)
    result = []
    for (method, condition, kind), group in sorted(_group(rows, metric).items()):
        if not group.keys() <= set(sizes):
            raise ValueError("unplanned roster size")
        expected = len({key for trials in group.values() for key in trials})
        reference = _valid(group[sizes[0]])
        points = []
        for size in sizes:
            trials = _valid(group[size])
            points.append({
                "size": size, "score": _score(trials, metric),
                "cases": len({m for m, _ in trials}), "trials": len(trials), "expected": expected,
                "errors": expected - len(trials), "complete": len(trials) == expected,
                **_paired(reference, trials, metric),
                **_diagnostics(list(trials.values()), metric == "correct", kind),
            })
        complete = all(point["complete"] for point in points)
        baseline, capacity = points[0]["score"], None
        if len(sizes) > 1 and complete and baseline > 0:
            for point in points:
                if point["score"] + 1e-12 < .9 * baseline:
                    break
                capacity = point["size"]
        for point in points:
            result.append({
                "method": method, "condition": condition, "kind": kind, "metric": metric, **point,
                "panel_complete": complete, "capacity": capacity,
                "capacity_censored": capacity == sizes[-1] if capacity is not None else None,
            })
    return result


def contrasts(rows: list[dict], metric: str) -> list[dict]:
    """At fixed N, compare one factor at a time on identical completed trials.

    For conditions the reference is 'reference'. For methods it is 'full'.
    Include direct comparisons for random vs hard distractors and short vs padded panels.
    Negative drops favor the alternative. Intervals are pointwise.
    """
    groups = _group(rows, metric)
    result = []
    for (method, condition, kind), group in sorted(groups.items()):
        comparisons = [("condition", method, "reference"), ("method", "full", condition)]
        if method in ("oracle-hard", "oracle-only"):
            comparisons.append(("oracle", "oracle-random", condition))
        if method in ("padded", "padded-prose"):
            comparisons.append(("padding", "short", condition))
        for comparison, ref_method, ref_condition in comparisons:
            reference = groups.get((ref_method, ref_condition, kind))
            if reference is None or reference is group:
                continue
            for size in sorted(reference.keys() | group.keys()):
                before, after = reference.get(size, {}), group.get(size, {})
                expected = len(before.keys() | after.keys())
                keys = _valid(before).keys() & _valid(after).keys()
                left = {key: before[key] for key in keys}
                right = {key: after[key] for key in keys}
                result.append({
                    "comparison": comparison, "kind": kind, "metric": metric, "size": size,
                    "method": method, "condition": condition,
                    "reference_method": ref_method, "reference_condition": ref_condition,
                    "expected": expected, "complete": len(keys) == expected,
                    "reference_score": _score(left, metric), "score": _score(right, metric),
                    **_paired(left, right, metric),
                })
    return result
