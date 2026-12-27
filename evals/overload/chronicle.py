"""Experiment D. Pair each return across memory conditions, nested rosters and owner positions."""

from __future__ import annotations

import json
import random
from html import unescape
from collections import defaultdict
from statistics import fmean
from pathlib import Path

from evals.overload import chronicle_report, chronology, curve, jobs, models, panels, poke, recall, rules, short


def rosters(workers: list[str], group: list[dict], attempt: int, sizes: tuple = ()) -> dict[int, list[str]]:
    """Each owner rotates through the three thirds. Grow the gaps around them, keeping earlier draws in order."""
    sizes, seed = sizes or panels.SIZES, f"D/{group[0]['id']}"
    targets = [q["right"][0] for q in group]
    if len(set(targets)) != len(targets) or not set(targets) <= {w for w in workers if w.strip()}:
        raise ValueError("Missing or duplicate owner")
    random.Random(seed).shuffle(targets)
    rng = random.Random(f"{seed}/{attempt}")
    others = [n for n in workers if n.strip() and n not in targets]
    rng.shuffle(others)
    # Choose distinct slots within each third of the smallest list. Use the same percentiles at all sizes.
    order = []
    for third in range(3):
        names = [n for i, n in enumerate(targets) if (i + attempt - 1) % 3 == third]
        width = len(_third(sizes[0], third))
        jitter = rng.random()
        for name, slot in zip(names, rng.sample(range(width), len(names)), strict=True):
            order.append((third, (slot + jitter) / width, name))
    order.sort()
    gaps = [[] for _ in range(len(order) + 1)]
    lists = {}
    for size in sizes:
        listed = []
        for i, (third, fraction, name) in enumerate([*order, (3, 0, None)]):
            slots = _third(size, third)
            slot = size if name is None else slots[int(fraction * len(slots))]
            needed = slot - len(listed) - len(gaps[i])
            if not 0 <= needed <= len(others):
                raise ValueError("Non-nested draw or short registry")
            gaps[i].extend(others.pop() for _ in range(needed))
            listed.extend(gaps[i])
            if name is not None:
                listed.append(name)
        if len(set(listed)) != size:
            raise ValueError("Duplicate worker in D roster")
        lists[size] = listed
    return lists


def _third(size: int, third: int) -> range:
    return range((third * size + 2) // 3, ((third + 1) * size + 2) // 3)


def tasks(data: dict, *, published_check: bool = False, cards: dict | None = None) -> list[dict]:
    """The five possible requests differ only in their final user message. A random one of them goes first, so that the
    other four can reuse the chat and the list at a tenth of the price."""
    output = []
    for who, person in data.items():
        rng, (arms, sizes) = random.Random(f"D/order/{who}"), chronicle_report.design({who: person})
        start, shorten = len(output), []
        for attempt in range(1, panels.TRIES + 1):
            waves = [], []
            for panel, group in chronology.groups(person):
                histories = person["views"][panel]["histories"]
                for size, listed in rosters(person["workers"], group, attempt, sizes).items():
                    for arm in arms:
                        first = rng.choice(group)
                        for q in group:
                            given = dict(
                                text=q["text"],
                                moment=person["today"],
                                names=listed,
                                same_list=True,
                                registry=person["workers"],
                                conversation=histories["native" if arm in panels.LISTS else arm],
                            )
                            if arm in panels.LISTS:
                                shorten.append((given, arm))
                            key, wave = f"{q['id']}/{arm}-{size}/{attempt}", int(q is not first)
                            waves[wave].append(dict(key=key, input=given, group=f"{who}/{attempt}/{wave}"))
            for wave in waves:
                rng.shuffle(wave)
                output.extend(wave)
        if shorten:
            from evals.overload import fix

            fix.shorten(
                person["workers"], fix.replayed(person), shorten,
                cards=cards and cards[who], published_check=published_check,
            )
        for task in output[start:]:
            task["print"] = jobs.fingerprint(task["input"], person["protocol"])
    if not output or len(output) != len({t["key"] for t in output}):
        raise ValueError("Missing or duplicate D trials")
    return output


def cohort(ids: list[str], home: Path, simulated: bool, chat: str = "long") -> dict:
    data = {}
    for who in ids:
        path = home / "people" / f"{who}.json"
        if not path.is_file():
            raise ValueError(f"Missing D replay for {who}. Run make --experiment D --chat {chat} first.")
        bundle = json.loads(path.read_text())
        p = bundle["person"]
        if jobs.fingerprint(p) != bundle["print"]:
            raise ValueError(f"Frozen D replay for {who} has changed")
        data[who] = (short if chat == "short" else chronology).load(p, who, simulated)
    return data


def audit(data: dict, folder: Path, source: str) -> None:
    """One row per task, even for evidence missing from the summary. Include packets for a separate human check."""
    design, review, cuts = [], [], []
    for who, p in data.items():
        membership = {q["id"]: key for key, group in chronology.groups(p) for q in group}
        for q in p["questions"]:
            (owner,) = q["right"]
            key = membership[q["id"]]
            views = p["views"][key]
            assessment = q["assessment"]
            review.append(recall.prompt(recall.review(p["conversation"], q["episode"], owner)))
            design.append(
                dict(
                    source=source,
                    person=who,
                    question=q["id"],
                    topic=q["topic"],
                    workers=len(p["workers"]),
                    panel=key,
                    intent=q["intent"],
                    **{k: q[k] for k in ("start", "end", "cycles", "age_days", "status", "retention") if k in q},
                    **({"cutoff": p["replay"]["cutoff"]} if "replay" in p else {}),
                    agreement=assessment["agreement"],
                    owner_in_summary=assessment["owner_in_summary"],
                    owner_in_tail=assessment["owner_in_tail"],
                    summary_lines_removed=len(views["summary"]),
                    recent_turns_removed=len(views["tail"]),
                    **{f"{arm}_tokens": n for arm, n in views["tokens"].items()},
                )
            )
            cuts.append(
                json.dumps(
                    dict(
                        question=q["id"],
                        panel=key,
                        reviews=q["reviews"],
                        marked=assessment,
                        summary=views["summary"],
                        tail=views["tail"],
                    )
                )
            )
    curve.write_table(folder / "design.csv", design)
    replays = [
        dict(
            source=source,
            person=who,
            topics=len(p["replay"]["episodes"]),
            reports=sum(e["reports"] for e in p["replay"]["episodes"].values()),
            skipped_approvals=sum(e.get("skipped", 0) for e in p["replay"]["episodes"].values()),
            workers=len(p["workers"]),
            summaries=len(p["replay"]["summaries"]),
        )
        for who, p in data.items()
        if "replay" in p
    ]
    if replays:
        curve.write_table(folder / "replay.csv", replays)
    (folder / "evidence.jsonl").write_text("\n".join(review) + "\n")
    (folder / "cuts.jsonl").write_text("\n".join(cuts) + "\n")
    (folder / "instructions.txt").write_text(recall.INSTRUCTIONS + "\n")


def baselines(data, trials, folder, source):
    """Rules receive the same visible inputs. Never consult private worker instructions."""
    owners = {q["id"]: q["right"][0] for p in data.values() for q in p["questions"]}
    seen, observations = {}, defaultdict(list)
    for task in trials:
        qid, label, _ = task["key"].split("/")
        arm, size = label.split("-")
        if arm in panels.LISTS:  # chosen for this question, so it isn't the same for all five
            continue
        given, owner, who = task["input"], owners[qid], task["group"].split("/")[0]
        history, listed = given["conversation"], given["names"]
        cache_key = (who, history)
        if cache_key not in seen:
            text = unescape(unescape(history)).casefold()
            seen[cache_key] = {n for n in data[who]["workers"] if n.strip() and n.casefold() in text}
        overlap = [n for n in listed if n in seen[cache_key]]
        observations[arm, int(size)].append(
            dict(
                overlap=len(overlap),
                sole_owner_overlap=overlap == [owner],
                first_overlap=bool(overlap) and overlap[0] == owner,
                last_listed=listed[-1] == owner,
                latest_report=rules.latest_report(given) == owner,
                list_bm25=rules.list_only(given) == owner,
            )
        )
    rows = []
    for (arm, size), obs in sorted(observations.items()):
        stats = {k: fmean(row[k] for row in obs) for k in obs[0]}
        if max(stats[k] for k in ("first_overlap", "last_listed", "latest_report")) > 1 / chronology.BLOCK + 1e-10:
            raise ValueError("A rule ignoring the current question beat the shared-panel bound")
        rows.append(dict(source=source, condition=arm, size=size, trials=len(obs), **stats))
    curve.write_table(folder / "baselines.csv", rows)


def execute(args, ids: list[str], home: Path, paid) -> None:
    home = home / "short" if args.chat == "short" else home
    if args.command == "make":
        return (short if args.chat == "short" else chronology).build(ids, paid, home, args.rehearse)
    data = cohort(ids, home, args.rehearse, args.chat)
    lists, written = [name for name in panels.LISTS if name in getattr(args, "list", ())], None
    if args.command == "cards" or any(panels.LISTS[name].cards for name in lists):
        from evals.overload import cards

        if args.chat == "short":
            raise ValueError("D's short chat has no list with +cards. Use --chat long")
        if args.command == "cards":
            return cards.write(data, paid, home, models.HAIKU)
        written = cards.saved(home / cards.FILE, data, models.HAIKU)
    if lists:  # the other conditions change the chat, to explain why every name is hard
        data = {who: {**p, "arms": ("native", *lists)} for who, p in data.items()}
    published = getattr(args, "published_check", False)
    trials = tasks(data, published_check=published, cards=written)
    if args.command == "review":
        from evals.overload import audit as checks

        native = {t["key"]: t["input"] for t in trials}
        folder = args.out or home / "review" / jobs.fingerprint(ids, data, args.size)

        # Never let reviewers intersect two different draws of the same targets. Rotate the third with
        # only one owner across the three groups, so every third contains five correct answers.
        draws = {
            q["id"]: 1 + i % panels.TRIES
            for p in data.values()
            for i, (_, group) in enumerate(chronology.groups(p))
            for q in group
        }

        if any(args.size not in p.get("sizes", panels.SIZES) for p in data.values()):
            raise ValueError("The small D only has lists of 10 and 1,000")

        def view(q):
            return native[f"{q['id']}/native-{args.size}/{draws[q['id']]}"]

        return checks.review(data, folder, args.answers, view=view)
    source = f"D, {args.chat} chat, " + ("rehearsal with stand-ins" if args.rehearse else f"by {models.HAIKU}")
    manifest = dict(
        source=source,
        model=models.HAIKU,
        people=ids,
        fixtures=jobs.fingerprint(data),
        trials={t["key"]: t["print"] for t in trials},
    )
    folder = args.out or home / "reports" / jobs.fingerprint(manifest)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "manifest.json"
    if (path.exists() and json.loads(path.read_text()) != manifest) or (not path.exists() and any(folder.iterdir())):
        raise ValueError("This output directory describes another study. Choose a new --out.")
    path.write_text(json.dumps(manifest, indent=1) + "\n")
    status = folder / "status.json"
    if args.command != "offline":
        status.write_text(json.dumps(dict(state="incomplete", manifest=jobs.fingerprint(manifest))) + "\n")
    audit(data, folder, source)
    baselines(data, trials, folder, source)
    if lists:
        from evals.overload import fix

        fix.on_the_list({q["id"]: (q["kind"], *q["right"]) for p in data.values() for q in p["questions"]}, trials, folder)
    print(f"{source}, {len(trials)} planned trials. Design audit in {folder}")
    if args.command == "offline":
        return
    log = home / "results" / "haiku.jsonl"
    if args.command == "run":
        rows = paid(log, trials, poke.route, models.HAIKU)
    elif published:
        rows = fix.published_answers(log, trials, f"D-{args.chat}")
    else:
        rows = jobs.answers(log, trials)
    if len(rows) != len(trials):
        raise ValueError(f"Incomplete D study ({len(rows)}/{len(trials)}). No estimate. Resume the same run.")
    chronicle_report.report(data, rows, folder, source)
    status.write_text(
        json.dumps(dict(state="complete", manifest=jobs.fingerprint(manifest), rows=jobs.fingerprint(rows))) + "\n"
    )
