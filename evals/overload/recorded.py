"""Separate saved routing decisions from offline shortlist visibility on the same recorded messages."""

from __future__ import annotations

import csv
import random
import re
from collections import defaultdict
from pathlib import Path
from statistics import fmean

from . import history, plan, ranking

SIZES = (250, 500, 1000)


def distractors() -> list[tuple[str, str]]:
    """Name extra workers from development plans. Their one request is the planned job, without any model calls."""
    workers = {}
    for who in plan.group("development"):
        for topic in plan.plan(who)["topics"]:
            title = (topic["thing"] or topic["job"]).title()
            name = f"{topic['contact'] or 'Reminder'} {title}"
            workers.setdefault(name, topic["job"])
    return list(workers.items())


def _draw(turn, pool, rng):
    # Exclude collisions even with recorded workers that did not yet exist.
    used = set(turn.requests)
    for name, job in rng.sample(pool, len(pool)):
        if name not in used and not turn.recorded_name(name):
            used.add(name)
            yield name, job
    raise ValueError(f"Not enough distinct extra workers for {turn.id}")


def hybrid(turn: history.Turn, attempt: int, pool: list[tuple[str, str]]) -> dict:
    """Replace only workers outside the saved ten. Keep every position and latest request time."""
    keep = set(turn.shown["stress10", attempt])
    candidates = _draw(turn, pool, random.Random(f"bridge/{turn.id}/{attempt}"))
    roster = {}
    for name, log in turn.requests.items():
        if name in keep:
            roster[name] = log
        else:
            extra, job = next(candidates)
            roster[extra] = [(max(at for at, _ in log), job)]
    return roster


def expanded(turn: history.Turn, pool: list[tuple[str, str]], seed: int):
    """Add nested distractors without reading the current query or answer.

    Insert each after a random worker created before the visible conversation, at that worker's first request
    time. Each recorded worker keeps its original requests and relative position.
    """
    started = min(re.findall(r'timestamp="([^"]+)"', turn.conversation), default=turn.at)
    anchors = [name for name, log in turn.requests.items() if log[0][0] < started]
    if not anchors or len(turn.requests) >= SIZES[0]:
        raise ValueError(f"Cannot expand the recorded list at {turn.id}")
    rng = random.Random(f"expand/{turn.id}/{seed}")
    candidates = _draw(turn, pool, rng)
    after = defaultdict(dict)
    count = len(turn.requests)
    for size in SIZES:
        while count < size:
            name, job = next(candidates)
            anchor = rng.choice(anchors)
            after[anchor][name] = [(turn.requests[anchor][0][0], job)]
            count += 1
        roster = {}
        for name, log in turn.requests.items():
            roster[name] = log
            roster.update(after[name])
        yield size, roster


def profile(query, conversation, right, requests) -> dict[str, float]:
    """Expected chance that at least one accepted worker is in the top ten, with uniform tie breaks."""
    return {
        method + "_at10": ranking.hit_at(ranking.scores(method, query, requests, history=conversation), right, 10)
        for method in ranking.METHODS
    }


def bridge(returning: list[history.Turn], pool: list[tuple[str, str]]) -> list[dict]:
    """At the original list length, how much does swapping in planned distractors change retrieval?"""
    pairs = []
    for turn in sorted(returning, key=lambda t: t.id):
        original = profile(turn.query, turn.conversation, turn.right, turn.requests)
        for attempt in history.TRIES:
            changed = profile(turn.query, turn.conversation, turn.right, hybrid(turn, attempt, pool))
            pairs.append((turn.topic, original, changed))
    rows = []
    for metric in ("bm25_at10", "bm25-context_at10", "mix_at10"):
        topics = defaultdict(list)
        for topic, original, changed in pairs:
            topics[topic].append(changed[metric] - original[metric])
        low, high = history.interval([(sum(values), len(values)) for values in topics.values()])
        rows.append(
            dict(
                metric=metric,
                cases=len(returning),
                topics=len(topics),
                matched_panels=len(pairs),
                historical=fmean(old[metric] for _, old, _ in pairs),
                hybrid=fmean(new[metric] for _, _, new in pairs),
                hybrid_minus_historical=fmean(d for values in topics.values() for d in values),
                low=low,
                high=high,
            )
        )
    return rows


def retrieval(returning: list[history.Turn], followups: list[history.Turn], seeds, pool) -> list[dict]:
    """One original panel per message and one panel per seed at each expanded size."""
    groups = defaultdict(list)
    for cohort, turns in (("returning", returning), ("follow-up", followups)):
        for turn in turns:
            panels = [("recorded", turn.requests)]
            for seed in seeds:
                panels.extend(expanded(turn, pool, seed))
            for size, requests in panels:
                metrics = profile(turn.query, turn.conversation, turn.right, requests)
                row = (turn.id, len(requests), metrics)
                groups[cohort, size].append(row)
                if cohort == "returning" and len(turn.right) == 1:
                    groups["single-owner", size].append(row)
    rows = []
    for (cohort, size), panels in groups.items():
        ids, lengths, profiles = zip(*panels)
        rows.append(
            dict(
                cohort=cohort,
                workers=size,
                cases=len(set(ids)),
                panels=len(panels),
                min_workers=min(lengths),
                max_workers=max(lengths),
                **{key: fmean(p[key] for p in profiles) for key in profiles[0]},
            )
        )
    return sorted(rows, key=lambda row: ("returning", "single-owner", "follow-up").index(row["cohort"]))


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def validate(root: Path, folder: Path, *, seeds=(0, 1, 2)) -> None:
    """Verify PR #1 and write only aggregate results. Neither replay nor generation needs a provider."""
    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("Choose one or more distinct expansion seeds")
    returning, followups = history.load(root)
    single = [turn for turn in returning if len(turn.right) == 1]
    routing = [
        dict(cohort=cohort, **row)
        for cohort, turns in (("returning", returning), ("single-owner", single))
        for row in history.routing(turns)
    ]
    pool = distractors()
    paired = bridge(returning, pool)
    visibility = retrieval(returning, followups, seeds, pool)
    folder.mkdir(parents=True, exist_ok=True)
    _write(folder / "routing.csv", routing)
    _write(folder / "followups.csv", history.followup_stats(followups))
    _write(folder / "retrieval.csv", visibility)
    _write(folder / "bridge.csv", paired)
    (folder / "source.txt").write_text(
        f"PR #1 {history.COMMIT}\nDevelopment plans, seeds {', '.join(map(str, seeds))}\n", encoding="utf-8"
    )
    print(
        f"Saved PR #1 routing on {len(returning)} returns was correct {routing[0]['score']:.1%} of the time "
        f"with 10 workers shown and {routing[2]['score']:.1%} with all shown."
    )
    print(
        f"Offline top-10 visibility on recorded and expanded lists in {folder / 'retrieval.csv'}. No new model calls."
    )
