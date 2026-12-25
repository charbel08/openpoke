"""Offline checks on the same frozen fixtures and matched panels used for first handoffs."""

from __future__ import annotations

import json
import random
import re
from collections import Counter, defaultdict
from html import unescape
from pathlib import Path
from statistics import fmean

from . import curve, jobs, memory, padding, panels, ranking, rules


def _fixed_handoff(data, tries):
    """Reuse the last worker in the transcript regardless of the question or visible list."""
    rows = {}
    for person in data.values():
        history = unescape(unescape(person["conversation"]))
        mentions = re.findall(r"\[SUCCESS\] (.*?):", history)
        target = next((name for name in reversed(mentions) if name in person["workers"]), person["workers"][-1])
        for q in person["questions"]:
            for arm in panels.A:
                for n in range(1, tries + 1):
                    rows[f"{q['id']}/{arm}/{n}"] = {"gave_to": [target]}
    found = curve.table(data, rows)
    if any(group != found["1000"] for group in found.values()):
        raise ValueError("A fixed handoff changed grade when the list changed")
    return {arm: curve.share(group) for arm, group in found.items()}


def _baselines(person, q, names):
    """Ordered baselines use the displayed names. Rankers can access earlier handoffs to those workers."""
    right = tuple(q["right"])
    stats = dict(always_new=int(not right), last_visible=int(names[-1] in right), random_at1=len(right) / len(names))
    if not right:
        return stats
    requests = {name: person["requests"][name] for name in names}
    for method in ranking.METHODS:
        scores = ranking.scores(method, q["text"], requests, history=person["conversation"])
        for k in (1, 10):
            stats[f"{method}_at{k}"] = ranking.hit_at(scores, right, k)
    return stats


def _check(person, q, variants):
    """Validate the actual panel inputs, before any effects are estimated."""
    master = person["workers"]
    for arm, panel in variants.items():
        size = int(arm.split(",")[0])
        if (
            panel["registry"] != master
            or len(set(panel["names"])) != size
            or len(panel["names"]) != size
            or panel["text"] != q["text"]
            or panel["moment"] != person["today"]
        ):
            raise ValueError(f"Invalid registry, question or panel size for {q['id']} in {arm}")
    short, full = variants["10"]["names"], variants["1000"]["names"]
    if full != master or not set(q["right"]) <= set(short):
        raise ValueError("Size sweep lost a worker")
    previous = []
    for arm in panels.A:
        kept = set(previous)
        names = variants[arm]["names"]
        if [n for n in names if n in kept] != previous:
            raise ValueError("Nested lists changed order")
        previous = names
    rows = padding.render(full).splitlines()
    for arm in variants.keys() & set(panels.B):
        body = variants[arm]["body"].splitlines()
        same = {n for n, (a, b) in enumerate(zip(rows, body, strict=True)) if a == b}
        if variants[arm]["names"] != short or same != {full.index(name) for name in short}:
            raise ValueError("Padding moved or changed a retained worker")
    if panels.C[0] in variants:
        shown, hidden, masked, both = (variants[a] for a in panels.C)
        if (
            shown["names"] != masked["names"]
            or shown["names"] != short
            or hidden["names"] != both["names"]
            or shown["conversation"] != hidden["conversation"]
            or masked["conversation"] != both["conversation"]
            or shown["conversation"] == masked["conversation"]
            or q["right"][0] in hidden["names"]
            or sum(a != b for a, b in zip(short, hidden["names"], strict=True)) != 1
        ):
            raise ValueError("History and visibility do not vary independently")


def _check_memory(person, q, attempt, variants):
    """Between the four cells, only the task in the chat and the worker on the list may change."""
    full = person["conversation"]
    for size, arms in panels.MIXED.items():
        if arms[0] not in variants:
            continue
        (right,) = q["right"]
        both, chat, listed, neither = (variants[a] for a in arms)
        place = both["names"].index(right)
        others = [n for n in both["names"] if n != right]
        kept = [n for n in chat["names"] if n in set(others)]
        if (
            both["names"] != listed["names"]
            or chat["names"] != neither["names"]
            or set(both["names"]) != set(variants[size]["names"])
            or place * panels.TRIES // int(size) != attempt - 1
            or right in chat["names"]
            or kept != others
            or len(chat["names"]) != (10 if size == "10" else 999)
            or both["conversation"] != full
            or chat["conversation"] != full
            or listed["conversation"] != neither["conversation"]
            or panels._masked(listed["conversation"], right) != listed["conversation"]
            or len(memory.turns(listed["conversation"])[1]) >= len(memory.turns(full)[1])
        ):
            raise ValueError(f"The memory cells of {q['id']} differ in more than the task and the worker")


def _check_same(person, seen):
    """One message and one list per person and attempt. Only the chat, the time and the right answer may change."""
    for (arm, attempt), group in seen.items():
        owners = [q["right"][0] for q, _ in group]
        if (
            len({(given["text"], *given["names"]) for _, given in group}) != 1
            or len(set(owners)) != len(owners)
            or not set(owners) <= set(group[0][1]["names"])
            or len(group[0][1]["names"]) != int(arm.split(",")[0])
            or any(given["registry"] != person["workers"] for _, given in group)
            or any(rules.latest_report(given) != q["right"][0] for q, given in group)
        ):
            raise ValueError(f"The drafts of {person['person']} differ in more than the chat, or don't have one answer")


def _rules(person, q, given):
    """The fake Pokes on exactly this panel. The word search also reads what each worker was asked to do before."""
    right = tuple(q["right"])
    logs = {n: [r for r in person["requests"][n] if r[0] < given["moment"]] for n in given["names"]}
    found = {"random": len(set(right) & set(given["names"])) / len(given["names"])}
    found |= {name: float(rule(given) == right[0]) for name, rule in rules.RULES.items()}
    return found | {"word search": ranking.hit_at(ranking.scores("bm25", given["text"], logs), right, 1)}


def offline(data, folder, tries, rehearsal):
    """Only rank the natural size sweep. Controlled visibility in the other arms is a design property."""
    source = "rehearsal" if rehearsal else "frozen"
    fixed = _fixed_handoff(data, tries)
    designs, ranked, exclusions, gaps = defaultdict(list), defaultdict(list), Counter(), defaultdict(list)
    ruled = defaultdict(list)
    for who, person in data.items():
        same = defaultdict(list)
        for q in panels.questions(person):
            kind = q["kind"]
            arms = [arm for arm in panels.ARMS if panels.fits(q, arm)]
            for arm in arms:
                if reason := panels.exclusion(person, q, arm):
                    exclusions[kind, arm, reason] += 1
            for n in range(1, tries + 1):
                variants = {}
                for arm in arms:
                    given = panels.panel(person, q, arm, n)
                    if given is None:
                        continue
                    variants[arm] = given
                    names = given["names"]
                    designs[kind, arm].append((len(names), bool(set(names) & set(q["right"]))))
                    if arm in panels.B:
                        gaps[kind, arm].append(padding.gap(person["filler"][panels.FILLER[arm]], f"{q['id']}/{n}"))
                    if arm in panels.A:
                        ranked[kind, arm].append(_baselines(person, q, names))
                    if arm in panels.C + panels.D:
                        ruled[arm].append(_rules(person, q, given))
                    if arm in panels.SAME:
                        same[arm, n].append((q, given))
                if kind != "draft":
                    _check(person, q, {a: v for a, v in variants.items() if a not in panels.D})
                    _check_memory(person, q, n, variants)
        _check_same(person, same)
        print(f"Checked {who}", flush=True)
    design, baselines = [], []
    for (kind, arm), rows in designs.items():
        sizes, visible = zip(*rows)
        design.append(
            dict(
                source=source,
                kind=kind,
                arm=arm,
                questions=len(rows) // tries,
                trials=len(rows),
                visible=sizes[0],
                owner_visible=fmean(visible) if kind != "new" else None,
                largest_length_gap=max(gaps[kind, arm], default=None),
            )
        )
    for (kind, arm), rows in ranked.items():
        baselines.append(
            dict(
                source=source,
                kind=kind,
                workers=arm,
                trials=len(rows),
                **{k: fmean(row[k] for row in rows) if k in rows[0] else None for k in ranked["return", "10"][0]},
            )
        )
    excluded = [
        dict(kind=kind, arm=arm, reason=reason, questions=count)
        for (kind, arm, reason), count in sorted(exclusions.items())
    ]
    folder.mkdir(parents=True, exist_ok=True)
    curve.write_table(folder / "design.csv", design)
    curve.write_table(folder / "exclusions.csv", excluded)
    curve.write_table(folder / "baselines.csv", baselines)
    simple = [
        dict(source=source, arm=arm, trials=len(ruled[arm]), **{k: fmean(r[k] for r in ruled[arm]) for k in ruled[arm][0]})
        for arm in panels.ARMS
        if arm in ruled
    ]
    curve.write_table(folder / "rules.csv", simple)
    curve.write_table(
        folder / "fixed.csv",
        [dict(source=source, workers=arm, unchanged_dispatch_accuracy=score) for arm, score in fixed.items()],
    )
    print(f"{sum(len(v) for v in designs.values())} {source} panels verified. No model decisions.")
    for row in simple:
        print(f"{row['arm']:<26}" + "  ".join(f"{k} {v:.0%}" for k, v in row.items() if isinstance(v, float)))
    print(f"Fixed dispatch, 1,000 minus 10  {(fixed['1000'] - fixed['10']) * 100:+.1f} points")
    print(folder)


def review(data, folder: Path, answers=None):
    """Always regenerate prompts from the frozen fixtures. Do not use reviewer decisions to select cases."""
    from .poke import prompt

    blinded, keys = [], {}
    for person in data.values():
        for q in person["questions"]:
            given = panels.panel(person, q, "10", 1)
            page = prompt(**given)
            ident = jobs.fingerprint(page)
            if ident in keys:
                raise ValueError("Identical review prompts")
            blinded.append(dict(id=ident, prompt=page))
            keys[ident] = dict(
                id=ident,
                question=q["id"],
                kind=q["kind"],
                hint=q["hint"],
                expected=q["right"][0] if q["right"] else "NEW",
                names=given["names"],
            )
    random.Random(0).shuffle(blinded)
    folder.mkdir(parents=True, exist_ok=True)
    if not answers:
        for file, rows in (("prompts.jsonl", blinded), ("key.jsonl", keys.values())):
            with (folder / file).open("w", encoding="utf-8") as stream:
                for row in rows:
                    print(json.dumps(row, ensure_ascii=False), file=stream)
        print(f"{len(keys)} prompts. Share only {folder / 'prompts.jsonl'} with reviewers.")
        return

    if len({path.resolve() for path in answers}) != len(answers):
        raise ValueError("Supply one different file per reviewer")
    votes = defaultdict(list)
    for path in answers:
        rows = jobs.read(path)
        if Counter(row["id"] for row in rows) != Counter(keys.keys()):
            raise ValueError(f"{path} must contain each prompt ID exactly once")
        for row in rows:
            ident, label = row["id"], row["answer"]
            if label not in ("AMBIGUOUS", "NEW") and label not in keys[ident]["names"]:
                raise ValueError(f"Unknown worker in answer to {ident}")
            votes[ident].append(label)
    report = []
    for kind in curve.KINDS:
        items = [key for key, row in keys.items() if row["kind"] == kind]
        if items:
            report.append(
                dict(
                    kind=kind,
                    reviewers=len(answers),
                    questions=len(items),
                    unanimous_correct=sum(set(votes[i]) == {keys[i]["expected"]} for i in items),
                    any_ambiguous=sum("AMBIGUOUS" in votes[i] for i in items),
                    disagreement=sum(len(set(votes[i])) > 1 for i in items),
                )
            )
    curve.write_table(folder / "agreement.csv", report)
    print(folder / "agreement.csv")
    return report
