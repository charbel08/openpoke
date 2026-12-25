"""Offline calibration against PR #1. Only the archived tables contain model decisions."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from html import escape
from pathlib import Path
from statistics import fmean, median

from evals.overload import history
from evals.overload.experiment import plan, prepare, world_for
from evals.overload.generator import neutral_pool
from evals.overload.protocol import DESIGNS, design, preset, write_table
from evals.overload.ranking import METHODS, _tokens, hit_at, scores


def probes(query, conversation, right, requests):
    """No model. Evaluate structural shortcuts without using the query, then lexical retrieval."""
    names = list(requests)
    size = len(names)
    positions = {round((size - 1) * i / 4) for i in range(5)}
    suffixes = [tuple(n.lower().split()[-2:]) for n in names]
    counts = Counter(suffixes)
    # The cheap attack on the old generator guessed among five slots by the
    # rarity of each title's last two words. Score ties in expectation.
    rarity = {n: -counts[suffixes[i]] for i, n in enumerate(names)}
    grid = {names[i]: rarity[names[i]] for i in positions}
    words = Counter(word for n in names for word in _tokens(n))
    popular = {name: sum(words[word] for word in _tokens(name)) for name in names}
    query_words = set(_tokens(query))
    result = dict(workers=size, history_chars=len(conversation),
                  named=int(any(escape(n, quote=False) in conversation for n in right)),
                  query_overlap=int(any(query_words.intersection(_tokens(n)) for n in right)),
                  title_words=fmean(len(n.split()) for n in names),
                  prior_requests=fmean(len(log) for log in requests.values()),
                  chance_at1=len(right) / size, grid_hit=int(bool(grid.keys() & set(right))),
                  grid_rarity_at1=hit_at(grid, right, 1), rarity_at1=hit_at(rarity, right, 1),
                  popular_at1=hit_at(popular, right, 1))
    for method in METHODS:
        ranking = scores(method, query, requests, history=conversation)
        result[method + "_at10"] = hit_at(ranking, right, 10)
        if method in ("names", "bm25"):
            result[method + "_at1"] = hit_at(ranking, right, 1)
    return result


def aggregate(source, rows):
    # Each case has the same number of seeds within each reported cohort.
    return dict(source=source, cases=len({r[0] for r in rows}), panels=len(rows),
                **{key: (median if key == "history_chars" else fmean)(r[key] for _, r in rows)
                   for key in rows[0][1]})


def synthetic(tokenizer=None):
    """Materialize all four designs on dev. Check the panels actually passed to the renderer."""
    designs, profiles = [], defaultdict(list)
    groups = defaultdict(dict)
    for name in DESIGNS:
        cfg = dict(mode="offline", split="dev", cases=[], seeds=[0, 1, 2], repeats=1,
                   experiment=name, tokenizer=tokenizer, **preset(name))
        rows = []
        for task in plan(cfg):
            row, world, names, body = prepare(task)
            rows.append(row)
            key = row["message"], row["seed"]
            groups[key][name, row["size"], row["condition"], row["method"]] = (row, world, names, body)
            if name in ("A", "B"):
                requests = {w.name: [(w.at, w.request)] for w in world.workers}
                values = probes(world.query, world.conversation, (world.owner,), requests)
                label = f"synthetic-{row['size']}" if name == "A" else f"interference-{row['hard_visible']}"
                profiles[label].append((row["message"], values))
                if name == "A" and row["size"] == 100:
                    # Sensitivity only. The planned size contrast always keeps its original query.
                    for variant in ("explicit", "paraphrase", "contextual"):
                        alt = world_for({**task, "condition": variant})
                        if world.workers != alt.workers or world.conversation != alt.conversation:
                            raise ValueError("Wording check changed the roster or conversation")
                        result = probes(alt.query, alt.conversation, (alt.owner,), requests)
                        profiles[f"wording-{variant}"].append((row["message"], result))
        designs.extend(dict(experiment=name, **r) for r in design(rows))
    for key, panels in groups.items():
        check_panels(key, panels)
    return designs, [aggregate(label, rows) for label, rows in profiles.items()]


def check_panels(key, panels):
    def check(ok, detail):
        if not ok:
            raise ValueError(f"Unmatched {detail} for {key}")

    previous = ()
    anchor = panels["A", 10, "reference", "full"]
    for size in DESIGNS["A"][0]:
        row, w, names, _ = panels["A", size, "reference", "full"]
        check((w.owner, w.query, w.conversation, w.hard) ==
              (anchor[1].owner, anchor[1].query, anchor[1].conversation, anchor[1].hard), "A case")
        kept = set(previous)
        check(len(set(names)) == size and row["hard_visible"] == 2 and row["hit"] and
              tuple(worker for worker in w.workers if worker in kept) == previous, "A nested roster")
        previous = w.workers
    base = panels["B", 100, "low", "full"][1]
    for c, expected in zip(DESIGNS["B"][1], (0, 2, 5, 9)):
        row, w, _, _ = panels["B", 100, c, "full"]
        check(row["hard_visible"] == expected and w.owner == base.owner and row["hit"]
              and w.query == base.query and w.conversation == base.conversation
              and all(a.at == b.at and a.uid == b.uid and (a == b or b.name in w.hard)
                      for a, b in zip(base.workers, w.workers, strict=True)), "B replacements")
    full, world, _, _ = panels["C", 1000, "reference", "full"]
    check(world == panels["A", 1000, "reference", "full"][1], "C full roster")
    for method in ("short", "padded", "padded-prose"):
        row, w, names, _ = panels["C", 1000, "reference", method]
        check(w == world and names == anchor[2] and row["hard_visible"] == 2, "C retained panel")
        if method != "short":
            check(row["roster_units"] == full["roster_units"], "C length")
    for c in ("named", "masked"):
        visible, w, shown, _ = panels["D", 100, c, "short"]
        hidden, h, others, _ = panels["D", 100, c, "hidden"]
        check(w == h and shown == anchor[2] and visible["hit"] and not hidden["hit"] and
              sum(a != b for a, b in zip(shown, others, strict=True)) == 1 and
              visible["owner_in_history"] == (c == "named"), "D owner visibility")
    for method in ("short", "hidden"):
        _, named, _, body = panels["D", 100, "named", method]
        _, masked, _, other = panels["D", 100, "masked", method]
        check(body == other and named.workers == masked.workers and named.query == masked.query and
              named.conversation.replace(escape(named.owner), "Name not recorded") == masked.conversation,
              "D name in history")


def bridge(stress, followups):
    """Replace only distractors outside each saved ten-name view at the exact historical N."""
    original, hybrid, quick = [], [], []
    differences = defaultdict(lambda: defaultdict(list))
    for turn in stress:
        actual = probes(turn.query, turn.conversation, turn.right, turn.requests)
        original.append((turn.id, actual))
        for attempt in history.TRIES:
            pool = neutral_pool("historical/" + turn.id, attempt)
            changed = history.neutral_roster(turn, attempt, pool)
            comparison = probes(turn.query, turn.conversation, turn.right, changed)
            hybrid.append((turn.id, comparison))
            for metric in ("names_at1", "bm25_at1", "bm25_at10", "bm25-context_at10", "mix_at10"):
                differences[metric][turn.topic].append(comparison[metric] - actual[metric])
    for turn in followups:
        quick.append((turn.id, probes(turn.query, turn.conversation, turn.right, turn.requests)))
    paired = []
    for metric, topics in differences.items():
        grouped = [(sum(changes), len(changes)) for changes in topics.values()]
        low, high = history._interval(grouped)
        paired.append(dict(metric=metric, cases=len(stress), topics=len(topics), matched_panels=len(hybrid),
                           hybrid_minus_historical=fmean(x for v in topics.values() for x in v), low=low, high=high))
    return [aggregate("historical-full", original), aggregate("hybrid-full", hybrid),
            aggregate("historical-followups", quick)], paired


def validate(root: Path, folder: Path, tokenizer=None):
    stress, followups = history.load(root)
    designs, generated = synthetic(tokenizer)
    recorded, paired = bridge(stress, followups)
    routing = history.routing(stress)
    # Synthetic cases have exactly one acceptable owner. Keep this sensitivity
    # check distinct from the original estimate on all required returns.
    single = history.routing([t for t in stress if len(t.right) == 1])
    cohorts = [dict(cohort=name, **row) for name, rows in (("all", routing), ("single-owner", single))
               for row in rows]
    archived = history.followup_stats(followups)
    folder.mkdir(parents=True, exist_ok=True)
    for filename, rows in (("design", designs), ("profiles", recorded + generated), ("bridge", paired),
                           ("historical_routing", cohorts), ("historical_followups", archived)):
        write_table(folder / f"{filename}.csv", rows)
    units = hashlib.sha256(Path(tokenizer).read_bytes()).hexdigest() if tokenizer else "lexical"
    (folder / "source.txt").write_text(f"PR #1 {history.COMMIT}\nRoster units {units}\n", encoding="utf-8")
    print(f"Verified {sum(d['trials'] for d in designs)} synthetic panels across A–D. No new model calls.")
    print(f"PR #1 saved routing on {len(stress)} returns: {routing[0]['score']:.1%} → {routing[-1]['score']:.1%}")
    print("Offline retrieval diagnostics only. Synthetic routing remains unmeasured.")
    for r in recorded + generated:
        print(f"{r['source']:<23} blind guess {r['grid_rarity_at1']:6.1%}   "
              f"BM25@10 {r['bm25_at10']:6.1%}   with context {r['bm25-context_at10']:6.1%}")
    print(folder)
