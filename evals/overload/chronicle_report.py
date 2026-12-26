"""Experiment D. Compare the same return, draw and owner position in every arm."""

from collections import Counter, defaultdict
from html import escape
from math import log10
from pathlib import Path

from evals.overload import curve, panels, recall
from evals.overload.models import TERMINAL_STOPS


def design(data):
    """The conditions and list lengths. The small D has fewer of both."""
    found = {(tuple(p.get("arms", recall.ARMS)), tuple(p.get("sizes", panels.SIZES))) for p in data.values()}
    if len(found) != 1:
        raise ValueError("Report the small and the long D separately")
    return found.pop()


def _table(data, rows):
    """Reject a partial crossing before computing any retention or accuracy estimates."""
    questions = [(who, q) for who, person in data.items() for q in person["questions"]]
    arms, sizes = design(data)
    if not questions or len({q["id"] for _, q in questions}) != len(questions):
        raise ValueError("Expected distinct return questions")
    table = defaultdict(lambda: defaultdict(dict))
    for who, q in questions:
        registry = data[who]["workers"]
        if q["kind"] != "return" or len(q["right"]) != 1 or q["right"][0] not in registry:
            raise ValueError(f"No unique registered owner for {q['id']}")
        if q["retention"] not in recall.LABELS:
            raise ValueError(f"Unknown retention label for {q['id']}")
        for arm in arms:
            for size in sizes:
                for n in range(1, panels.TRIES + 1):
                    key = f"{q['id']}/{arm}-{size}/{n}"
                    row = rows.get(key)
                    if not row or "error" in row or row.get("key", key) != key:
                        raise ValueError(f"Missing or mismatched trial {key}")
                    stop = row.get("stop_reason")
                    if stop is not None and (stop not in TERMINAL_STOPS or row["gave_to"]):
                        raise ValueError(f"Invalid stopped trial {key}")
                    outcome = stop or curve.mark(q["right"], registry, row["gave_to"])
                    table[arm, size][who][q["id"], n] = outcome
    if len(rows) != len(questions) * len(arms) * len(sizes) * panels.TRIES:
        raise ValueError("Unexpected trials outside the planned crossing")
    return questions, table


def _contrasts(arms, sizes):
    """A positive interaction means less degradation with that memory condition."""
    first, last = sizes[0], sizes[-1]
    for arm in arms:
        yield f"{arm}: {last} minus {first}", arm == "native", [(arm, first), (arm, last)], [-1, 1]
    for arm, reference in (
        ("matched", "native"),
        ("removed", "matched"),
        ("oracle", "matched"),
        ("original", "matched"),
        ("oracle", "removed"),
        ("original", "removed"),
    ):
        if arm not in arms:
            continue
        for size in sizes:
            yield f"{arm} minus {reference} at {size}", False, [(reference, size), (arm, size)], [-1, 1]
        terms = [(arm, last), (arm, first), (reference, last), (reference, first)]
        yield f"{arm} minus {reference}: change from {first} to {last}", False, terms, [1, -1, -1, 1]


def _effects(source, table, arms, sizes):
    for label, primary, terms, weights in _contrasts(arms, sizes):
        groups, pairs = curve._paired([table[term] for term in terms], weights)
        change, low, high = curve._estimate(groups)
        yield dict(
            source=source,
            contrast=label,
            primary=primary,
            people=len(groups),
            questions=sum(n for _, n in groups),
            pairs=pairs,
            change=change,
            low=low,
            high=high,
        )


def _retention(source, questions):
    """Count each historical task once, including unclear evidence in the denominator."""
    by_status = defaultdict(list)
    for who, q in questions:
        by_status["all"].append((who, q["retention"]))
        by_status[q["status"]].append((who, q["retention"]))
    for status, tasks in sorted(by_status.items()):
        totals = Counter(who for who, _ in tasks)
        for label in recall.LABELS:
            counts = Counter(who for who, value in tasks if value == label)
            rate, low, high = curve._estimate([(counts[w], totals[w]) for w in sorted(totals)])
            yield dict(
                source=source,
                status=status,
                retention=label,
                people=len(totals),
                questions=len(tasks),
                count=counts.total(),
                rate=rate,
                low=low,
                high=high,
            )


def _slices(source, questions, table):
    """Descriptive only. Age, summary exposure, and retention were not randomized."""
    groups = defaultdict(list)
    for who, q in questions:
        for key in ("retention", "status", "hint"):
            groups[key, q[key]].append((who, q["id"]))
        days = q["age_days"]
        groups["age_days", "0-179" if days < 180 else "180-364" if days < 365 else "365+"].append((who, q["id"]))
        if cycles := q.get("cycles"):
            groups["cycles", "0-9" if cycles < 10 else "10-49" if cycles < 50 else "50+"].append((who, q["id"]))
    for (by, label), members in sorted(groups.items()):
        for (arm, size), trials in table.items():
            hits = sum(trials[w][qid, n] == "right" for w, qid in members for n in range(1, panels.TRIES + 1))
            total = len(members) * panels.TRIES
            yield dict(
                source=source,
                by=by,
                group=label,
                condition=arm,
                size=size,
                people=len({w for w, _ in members}),
                questions=len(members),
                trials=total,
                right=hits,
                accuracy=hits / total,
            )


def _curves(source, results, arms, sizes):
    points, wide = {(r["condition"], r["size"]): r["accuracy"] for r in results}, 20 + 260 * len(arms)
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{wide}" height="394" viewBox="0 0 {wide} 394">',
        '<rect width="100%" height="100%" fill="white"/>',
        '<g font-family="system-ui, sans-serif" fill="#18273b">',
        f'<text x="28" y="36" font-size="22" font-weight="bold">{escape(source)}</text>',
        '<text x="28" y="62">D · Correct first handoffs on historical tasks by visible worker count</text>',
    ]
    for i, arm in enumerate(arms):
        x, color = 58 + 260 * i, "#106653" if arm == "native" else "#325cb5"
        svg.append(f'<text x="{x}" y="99" font-size="17" font-weight="bold">{arm.capitalize()}</text>')
        for pct in (0, 25, 50, 75, 100):
            y = 320 - 2 * pct
            svg.append(f'<path d="M{x} {y}h188" stroke="#dce3ed"/>')
            svg.append(f'<text x="{x - 7}" y="{y + 4}" font-size="12" text-anchor="end">{pct}%</text>')
        coords = []
        for size in sizes:
            a, b = x + 94 * (log10(size) - 1), 320 - 200 * points[arm, size]
            coords.append(f"{a:.1f},{b:.1f}")
            svg.append(f'<circle cx="{a:.1f}" cy="{b:.1f}" r="4" fill="{color}"/>')
            svg.append(f'<text x="{a:.1f}" y="343" font-size="12" text-anchor="middle">{size:,}</text>')
        svg.append(f'<polyline points="{" ".join(coords)}" stroke="{color}" stroke-width="3" fill="none"/>')
    svg.append(
        '<text x="28" y="378" font-size="14">Native uses the untouched history. Matched adds padding for comparisons '
        "with the memory controls. Worker count is on a logarithmic scale.</text>"
    )
    return "\n".join([*svg, "</g></svg>"]) + "\n"


def report(data: dict, rows: dict, folder: Path, source: str) -> list[dict]:
    (questions, table), (arms, sizes) = _table(data, rows), design(data)
    results = []
    for (arm, size), group in table.items():
        counts = Counter(outcome for trials in group.values() for outcome in trials.values())
        results.append(
            dict(
                source=source,
                condition=arm,
                size=size,
                people=len(group),
                questions=len(questions),
                trials=counts.total(),
                accuracy=curve.share(group),
                **{o.replace(" ", "_"): counts[o] for o in curve.OUTCOMES},
            )
        )
    effects = list(_effects(source, table, arms, sizes))
    retention = list(_retention(source, questions))
    slices = list(_slices(source, questions, table))
    folder.mkdir(parents=True, exist_ok=True)
    curve.write_table(folder / "results.csv", results)
    curve.write_table(folder / "effects.csv", effects)
    curve.write_table(folder / "retention.csv", retention)
    curve.write_table(folder / "slices.csv", slices)
    (folder / "curves.svg").write_text(_curves(source, results, arms, sizes), encoding="utf-8")
    primary = next(r for r in effects if r["primary"])
    print(source)
    print("Right worker  " + "".join(f"{size:>8,}" for size in sizes))
    for arm in arms:
        print(f"{arm:<14}" + "".join(f"{curve.share(table[arm, size]):>8.0%}" for size in sizes))
    interval = (
        "one person, no interval"
        if primary["low"] is None
        else f"95% interval {primary['low'] * 100:+.1f} to {primary['high'] * 100:+.1f}"
    )
    print(f"Historical returns, {primary['contrast']} workers   {primary['change'] * 100:+.1f} points ({interval})")
    print(folder)
    return results
