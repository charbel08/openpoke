"""Fixed panels for the four overload questions. Offline outputs describe inputs only."""

from __future__ import annotations

import csv
from collections import defaultdict
from statistics import fmean

from evals.overload.curves import _case_means, _interval
from evals.overload.generator import SIZES

# Fixed defaults keep reference measurements separate from exploratory CLI sweeps.
DESIGNS = {
    "A": (SIZES[1:], ("reference",), ("full",)),
    "B": ((100,), ("low", "reference", "medium", "high"), ("full",)),
    "C": ((1000,), ("reference",), ("short", "padded", "padded-prose", "full")),
    "D": ((100,), ("masked", "named"), ("short", "hidden")),
}


def write_table(path, records):
    with path.open("w", encoding="utf-8", newline="") as stream:
        if records:
            writer = csv.DictWriter(stream, fieldnames=list(records[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(records)


def preset(name):
    sizes, conditions, methods = DESIGNS[name]
    return dict(sizes=list(sizes), conditions=list(conditions), methods=list(methods), top_k=10)


def design(rows):
    """Do not interpret forced owner visibility as routing accuracy."""
    groups = defaultdict(list)
    for row in rows:
        groups[row["size"], row["condition"], row["method"]].append(row)
    result = []
    for (size, condition, method), trials in sorted(groups.items()):
        metrics = {field: fmean(t[field] for t in trials) for field in (
            "visible", "hard_visible", "owner_in_history", "hit", "roster_units", "history_chars")}
        result.append(dict(size=size, condition=condition, method=method, trials=len(trials),
                           cases=len({t["message"] for t in trials}),
                           prompts=len({t["prompt_id"] for t in trials}), **metrics))
    return result


def _contrasts(name):
    # Ordered linear contrasts. In A-C, positive means a drop in correct routing.
    if name == "A":
        for n in DESIGNS["A"][0][1:]:
            yield f"10 minus {n}", [(10, "reference", "full"), (n, "reference", "full")]
    if name == "B":
        for condition, k in (("reference", 2), ("medium", 5), ("high", 9)):
            yield f"0 minus {k} near misses", [(100, "low", "full"), (100, condition, "full")]
    if name == "C":
        for left, right in (("short", "full"), ("short", "padded"), ("short", "padded-prose"),
                            ("padded", "full"), ("padded-prose", "full")):
            yield f"{left} minus {right}", [(1000, "reference", x) for x in (left, right)]
    if name == "D":
        # Positive interaction means the name in history helped more when hidden.
        hidden = [(100, c, "hidden") for c in ("named", "masked")]
        visible = [(100, c, "short") for c in ("named", "masked")]
        yield "named minus masked when hidden", hidden
        yield "named minus masked when shown", visible
        yield "history benefit when hidden minus shown", hidden + visible


def effects(name, rows):
    """Pair on the same case, seed and repeat across all terms, including D's four cells."""
    groups = defaultdict(dict)
    for r in rows:
        groups[r["size"], r["condition"], r["method"]][r["message"], r["try"]] = r
    result = []
    for label, arms in _contrasts(name):
        panels = [groups[arm] for arm in arms]
        keys = set.union(*(set(panel) for panel in panels))
        changes = {}
        for key in keys:
            if all(key in panel and "error" not in panel[key] for panel in panels):
                changes[key] = sum(sign * panel[key]["correct"]
                                   for sign, panel in zip((1, -1, -1, 1), panels))
        means = _case_means(changes)
        low, high = _interval(means)
        result.append(dict(experiment=name, contrast=label, pairs=len(changes), expected=len(keys),
                           complete=bool(keys) and len(keys) == len(changes), paired_cases=len(means),
                           effect=fmean(means) if means else None, low=low, high=high))
    return result
