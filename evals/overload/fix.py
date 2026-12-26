"""Rerun A and D with a short list. OpenPoke's own code picks the workers and writes the list.

Only the list changes. It is chosen from the same 10 to 1,000 workers whose names Poke sees otherwise, with the same
message, chat and time.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from itertools import groupby
from pathlib import Path
from statistics import fmean

from evals.overload import chronology, curve, jobs, memory, panels, plan, poke, short


# Two different stopping rules shared "batch-v2". Only these complete sets of answers from 4558255
# can be attributed to the published run. Keep them read-only and outside the resume path.
_PUBLISHED = {
    "A+C": "116105561e57348efb189aab14d10769440dcfd737e02195146b732d623742e3",
    "D-short": "45af64f33bc64e83cde8953e91d3deedd89e2938654ce09c57552368e640517f",
    "D-long": "03d3f51f022208cfcc0bcbe16f79a69a39328ce5f86725d80f39293b3f4fbb8f",
}


def published_answers(path: Path, tasks: list[dict], study: str) -> dict[str, dict]:
    """Require both the reconstructed input fingerprints and the published answers themselves."""
    rows = jobs.answers(path, tasks)
    checked = {t["key"]: rows.get(t["key"]) for t in tasks if "check" in t["input"]}
    encoded = json.dumps(checked, sort_keys=True, ensure_ascii=False).encode()
    if hashlib.sha256(encoded).hexdigest() != _PUBLISHED[study]:
        raise ValueError(f"Expected the complete published {study} check. See the --published-check commands in README.")
    return rows


def _log(asked, reports) -> list[tuple]:
    """What OpenPoke would have saved for its workers, oldest first."""
    entries = [(at, name, "request", text) for at, name, text in asked]
    return sorted(entries + [(at, name, "result", text) for at, name, text in reports], key=lambda entry: entry[0])


def saved(person: dict) -> list[tuple]:
    """For A–C. A result is only known for a task that is still in the chat."""
    asked = [(at, name, text) for name, requests in person["requests"].items() for at, text in requests]
    return _log(asked, memory.reports(person["conversation"]))


def _short_reports(person: dict, asked: list[tuple]) -> list[tuple]:
    """Keep the actual chat tail. Recover older reports only for user turns that Poke handed off."""
    reports = []
    _, tail = memory.turns(person["conversation"])
    given = defaultdict(set)
    for at, name, _ in asked:
        given[at].add(name)
    tasks = {t["id"]: t for t in person["tasks"] if t.get("reports")}
    for topic in plan.plan(person["person"])["topics"]:
        if topic["id"] not in tasks:
            continue
        task = tasks[topic["id"]]
        handed = []
        for turn in chronology.turns([topic], tasks):
            names = [name for name in task["workers"] if name in given[turn["at"]]]
            if names:
                handed.append((turn, names))
        if len(handed) != task["reports"]:
            continue
        for index, (turn, names) in enumerate(handed):
            if tail and turn["back_at"] >= tail[0]["at"]:
                break
            # poke.play takes the first recipient. The task records workers in order of first
            # appearance, which can't tell us who came first on a later multi-worker dispatch.
            if index and len(names) > 1:
                continue
            reports.append((turn["back_at"], names[0], turn["report"].strip()))
    return reports + memory.reports(person["conversation"])


def replayed(person: dict) -> list[tuple]:
    """For D. Only the long chat has a complete record of requests and results."""
    if "replay" in person:
        episodes = person["replay"]["episodes"].values()
        gave = [handoff for episode in episodes for handoff in episode["gave"]]
        asked = [(g["at"], name, text) for g in gave for name, text in zip(g["names"], g["instructions"], strict=True)]
        return _log(asked, [report for episode in episodes for report in memory.reports(episode["raw"])])

    who = person["person"]
    source = json.loads((short.SOURCE / "people" / f"{who}.json").read_text(encoding="utf-8"))
    asked = [(at, name, text) for name, requests in source["requests"].items() for at, text in requests]
    return _log(asked, _short_reports(person if "tasks" in person else short.source(who), asked))


def shorten(
    workers: list[str],
    log: list[tuple],
    pages: list[tuple[dict, str]],
    *,
    cards: list[tuple] | None = None,
    published_check: bool = False,
) -> None:
    """Replace the names on each page by a short list, which knows only what had happened by then."""

    def moment(page):
        return page[0]["moment"]

    known = set(workers)
    for now, group in groupby(sorted(pages, key=moment), key=moment):
        entries = [entry for entry in log if entry[0] < now and entry[1] in known]
        started = {name for _, name, _, _ in entries}
        group, written = list(group), []
        if any(panels.LISTS[kind].cards for _, kind in group):
            if cards is None:
                raise ValueError("This list needs the workers' matter cards")
            # OpenPoke only reads the newest card of each worker
            written = list({entry[1]: entry for entry in cards if entry[0] < now and entry[1] in known}.values())
        made = {}  # with the whole pool, every try has the same page
        with poke.workers(workers, entries + written):
            for given, kind in group:
                there = set(given["names"])
                if not there <= started:
                    raise ValueError("Short list includes workers without prior activity in the matched pool")
                names, listing = [n for n in workers if n in there], panels.LISTS[kind]
                page = kind, given["text"], *names
                if page not in made:
                    body = check = None
                    if listing.recent or listing.matching:
                        body = poke.short_list(names, given["text"], listing.recent, listing.matching, listing.cards)
                    if listing.similar:
                        read = entries + written if listing.cards else entries
                        check = poke.check(names, given["text"], listing.similar, read, listing.cards)
                    made[page] = body, check
                body, check = made[page]
                if body is not None:
                    given.update(names=poke.listed(body), body=body, same_list=False)
                if check:
                    given["check"] = dict(check)
                    if published_check:
                        given["check"]["protocol"] = "batch-v2"


def _order(key: tuple[str, str]) -> tuple[int, int]:
    return curve.KINDS.index(key[0]), list(panels.LISTS).index(key[1])


def on_the_list(owners: dict[str, tuple[str, str]], tasks: list[dict], folder: Path) -> None:
    """How often a short list has the right worker. This needs no answers, and Poke can hardly do better than this."""
    counts, shares = defaultdict(lambda: [0, 0]), defaultdict(lambda: defaultdict(list))
    for task in tasks:
        question, arm, _ = task["key"].split("/")
        name, _, size = arm.partition("-")  # D says "LRU-300", and A–C say "300, LRU"
        if arm in panels.SHORT:
            size, name = arm.split(",")[0], panels.SHORT[arm][1]
        if question in owners and name in panels.LISTS and "body" in task["input"]:  # not with every name on it
            kind, owner = owners[question]
            pool_size = task.get("pool_size", int(size))
            counts[kind, name, pool_size][0] += owner in task["input"]["names"]
            counts[kind, name, pool_size][1] += 1
            shares[kind, name][int(size)].append(owner in task["input"]["names"])
    rows = [dict(kind=k, list=name, workers=size, listed=n, trials=of) for (k, name, size), (n, of) in counts.items()]
    rows.sort(key=lambda row: (_order((row["kind"], row["list"])), row["workers"]))
    curve.write_table(folder / "lists.csv", rows)
    print("How often the right worker is on the short list, by number of workers")
    shown = {key: {size: fmean(hits) for size, hits in shares[key].items()} for key in sorted(shares, key=_order)}
    curve.print_shares({key: row for key, row in shown.items() if key[0] != "draft"})
    curve.print_shares({key: row for key, row in shown.items() if key[0] == "draft"}, all_drafts=True)
