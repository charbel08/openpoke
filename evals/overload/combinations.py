"""Routing costs and paired check outcomes for the full-pool A and draft C comparison."""

from collections import Counter, defaultdict
from math import fsum
from pathlib import Path

from evals.overload import curve, panels

WITHOUT, WITH = "BM25+cards", "BM25+check+cards"


def _costs(groups):
    for name in ("Every name", *panels.LISTS):
        a, c = groups[name, "A"], groups[name, "C"]
        for scope, trials in (("A", a), ("C", c), ("A+C", a + c)):
            if not trials or (scope == "A+C" and not (a and c)):
                continue
            total = fsum(cost for cost, _ in trials)
            yield dict(
                list=name,
                scope=scope,
                trials=len(trials),
                right=sum(right for _, right in trials),
                usd=f"{total:.9f}",
                usd_per_1000=f"{1000 * total / len(trials):.6f}",
            )


def _checks(pairs, questions):
    """Group both answers by whether the check arm actually showed any suggestions."""
    groups = defaultdict(Counter)
    for (qid, attempt), pair in pairs.items():
        if WITHOUT not in pair or WITH not in pair:
            raise ValueError(f"Missing paired check answer for {qid}/{attempt}")
        q, _ = questions[qid]
        before, _ = pair[WITHOUT]
        after, checks = pair[WITH]
        shown = any(q["right"][0] in check["shown"] for check in checks)
        counts = groups[q["kind"], bool(checks)]
        counts["pairs"] += 1
        counts["right_without_check"] += before == "right"
        counts["right_with_check"] += after == "right"
        counts["owner_shown"] += shown
        counts["owner_chosen_alone_when_shown"] += shown and after == "right"
        counts["duplicates_without_check"] += before == "duplicate"
        counts["duplicates_with_check"] += after == "duplicate"
        counts["duplicate_to_right"] += before == "duplicate" and after == "right"
    return [dict(kind=k, suggestions=s, **counts) for (k, s), counts in sorted(groups.items())]


def report(data: dict, rows: dict, folder: Path) -> None:
    """Use only the matched routing answers, including all calls for each attempt."""
    questions = {q["id"]: (q, p["workers"]) for p in data.values() for q in panels.questions(p)}
    groups, pairs = defaultdict(list), defaultdict(dict)
    for key, row in rows.items():
        qid, arm, attempt = key.split("/")
        base, name = panels.SHORT.get(arm, (arm, "Every name"))
        if base not in (panels.A[-1], panels.SAME[-1]):
            continue
        q, workers = questions[qid]
        outcome = curve.outcome(key, row, q["right"], workers, name)
        scope = "C" if q["kind"] == "draft" else "A"
        groups[name, scope].append((row["used"]["cost"], outcome == "right"))
        if q["kind"] in ("return", "draft") and name in (WITHOUT, WITH):
            pairs[qid, attempt][name] = outcome, row.get("checked", [])

    checks = _checks(pairs, questions)
    folder.mkdir(parents=True, exist_ok=True)
    curve.write_table(folder / "costs.csv", list(_costs(groups)))
    curve.write_table(folder / "checks.csv", checks)
