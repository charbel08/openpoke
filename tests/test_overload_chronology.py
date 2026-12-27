"""Exercise D with the same scheduler and a tiny stand-in cohort. No providers."""

import csv
import json
from collections import Counter
from datetime import datetime, timedelta

import pytest

from evals.overload import __main__ as cli, chronicle, chronology, jobs, make, models, panels, plan, poke, recall


def test_schedule_all_topics_and_distinct_return_probes():
    p = plan.plan("ellen")
    earlier = plan.plan("ellen")
    chronology.schedule(p)
    times = [datetime.fromisoformat(t["at"]) for t in p["topics"]]
    assert len(times) == 1250
    assert all(b - a >= timedelta(minutes=plan.APART) for a, b in zip(times, times[1:]))
    assert all("beat" in t for t in p["topics"])
    assert all("beat" not in t for t in earlier["topics"][: -plan.LIVE])
    assert len({q["topic"] for q in p["asks"]}) == plan.WRITE["return"] * plan.SETS
    assert all(q["kind"] == "return" and q["topic"] for q in p["asks"])
    with pytest.raises(ValueError, match="Missing"):
        chronology.turns(p["topics"], {})


def test_only_an_unshared_owner_from_the_replay_is_eligible():
    def episode(*recipients):
        return {"gave": [{"names": names} for names in recipients]}

    chat = {
        "workers": ["Main", "Also", "Shared", "Only", "Blank", ""],
        "episodes": {
            "one": episode(["Main"], ["Also"]),
            "two": episode(["Shared"]),
            "three": episode(["Shared"]),
            "four": episode(["Only"], ["Only"]),
            "five": episode(["Blank", ""]),
            "six": episode([]),
        },
    }
    assert chronology.owners(chat) == {"four": "Only"}


def test_same_evidence_for_five_distinct_targets_and_all_positions(monkeypatch, tmp_path):
    monkeypatch.setattr(chronology, "QUOTA", {"acted": 5})
    workers = [f"Registered {i:04}" for i in range(1150)]
    group = [dict(id=f"p-{n}", right=[workers[n]], text=f"Request {n}", start=n, stratum="acted") for n in range(5)]
    views = {"histories": {arm: f"{arm} view " + ", ".join(workers[:5]) for arm in recall.ARMS}}
    person = dict(today="2027-09-01", questions=group, workers=workers, protocol={}, views={"p-0": views})
    data = {"p": person}
    tasks = chronicle.tasks(data)
    assert tasks == chronicle.tasks(data) and len(tasks) == 375
    positions = {(w, size): set() for w in workers[:5] for size in panels.SIZES}
    for n in range(1, 4):
        before = []
        for size in panels.SIZES:
            cases = [t["input"] for t in tasks if t["key"].endswith(f"-{size}/{n}")]
            assert len(cases) == 25
            listed = cases[0]["names"]
            assert len(set(listed)) == size
            for name in workers[:5]:
                positions[name, size].add(listed.index(name) * 3 // size)
            assert [w for w in listed if w in before] == before
            assert Counter(c["conversation"] for c in cases) == Counter({v: 5 for v in views["histories"].values()})
            assert Counter(c["text"] for c in cases) == Counter({q["text"]: 5 for q in group})
            for c in cases:
                assert set(c) == {"text", "registry", "names", "same_list", "conversation", "moment"}
                assert c["registry"] == workers and c["names"] == listed and c["moment"] == person["today"]
            before = listed
    assert all(x == {0, 1, 2} for x in positions.values())
    for short in (workers[:999], workers[:999] + ["", " "]):
        with pytest.raises(ValueError):
            chronicle.rosters(short, group, 1)
    # One of each five goes first, so that the other four can reuse its chat and list.
    waves = {}
    for t in tasks:
        waves.setdefault(t["group"], []).append((t["input"]["conversation"], tuple(t["input"]["names"])))
    assert list(waves) == [f"p/{n}/{wave}" for n in (1, 2, 3) for wave in (0, 1)]
    for n in (1, 2, 3):
        first, rest = waves[f"p/{n}/0"], waves[f"p/{n}/1"]
        assert len(first) == len(set(first)) == 25 and Counter(rest) == dict.fromkeys(first, 4)
    chronicle.baselines(data, tasks, tmp_path, "fake")
    with (tmp_path / "baselines.csv").open() as f:
        assert all(float(row["first_overlap"]) == 0.2 for row in csv.DictReader(f))


@pytest.mark.parametrize(
    "args, problem",
    [
        (["--experiment", "D", "C", "--chat", "long"], "Run experiment D separately"),
        (["--experiment", "D", "--chat", "long", "--tries", "2"], "Run experiment D separately"),
        (["--experiment", "D"], "Choose --chat short or --chat long"),  # they cost very different amounts
        (["--experiment", "A", "--chat", "short"], "Only D has a --chat"),
    ],
)
def test_no_partial_or_mixed_crossings(args, problem, capsys):
    with pytest.raises(SystemExit):
        cli.main(["score", *args])
    assert problem in capsys.readouterr().err


def test_only_the_replay_allows_a_longer_summary(monkeypatch):
    monkeypatch.setattr(chronology.replay, "play", lambda **_: models.SUMMARY_TOKENS)
    before = models.SUMMARY_TOKENS
    assert chronology.play(turns=[]) == chronology.SUMMARY_ROOM == 2 * before
    assert models.SUMMARY_TOKENS == before  # A–C chats were made with this one


def _small_plan(who):
    topics = [
        dict(
            id=f"t{i:04}",
            job=f"check order {i}",
            contact="Acme",
            who="shop",
            thing="order",
            at=(datetime(2026, 1, 1, 9) + timedelta(days=i)).isoformat(timespec="minutes"),
        )
        for i in range(1, 41)
    ]
    asks = [
        dict(id=f"{who}-{i:03}", topic=t["id"], kind="return", hint="thing", set=1, similar=[])
        for i, t in enumerate(topics[:20])
    ]
    return dict(person=who, topics=topics, asks=asks)


def test_d_rehearsal_end_to_end(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "HERE", tmp_path)
    monkeypatch.setattr(plan, "plan", _small_plan)
    monkeypatch.setattr(make, "plan", _small_plan)
    monkeypatch.setattr(panels, "SIZES", (10, 30))
    monkeypatch.setattr(chronology, "QUOTA", {"waiting": 2, "acted": 2})
    monkeypatch.setattr(chronology, "BLOCK", 2)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    common = ["--experiment", "D", "--chat", "long", "--people", "ellen", "--rehearse"]
    mode = ["--cap", "100", "--at-once", "2"]
    cli.main(["make", *common, *mode])
    home = tmp_path / "rehearsal" / "chronology"
    assert not (tmp_path / "rehearsal" / "people").exists()
    data = chronicle.cohort(["ellen"], home, True)
    p = data["ellen"]
    assert len(p["replay"]["episodes"]) == 40
    assert len(p["replay"]["summaries"]) >= 2
    assert Counter(q["stratum"] for q in p["questions"]) == chronology.QUOTA
    panels_by_q = {q["id"]: p["views"][key] for key, group in chronology.groups(p) for q in group}
    for q in p["questions"]:
        assert q["cycles"] and q["episode"] not in p["conversation"]
        assert panels_by_q[q["id"]]["histories"]["native"] == p["conversation"]
        assert q["episode"] in panels_by_q[q["id"]]["histories"]["original"]
    # The stand-in's summary names the worker of one task in five. Its reviewers go by that name, so they miss the first
    # task, whose worker is called Errands. The request is there word for word, so it can't count as absent.
    found = {q["topic"]: q["retention"] for q in p["questions"]}
    assert found == {"t0001": "unclear", "t0002": "task", "t0004": "task", "t0006": "linked"}
    out = tmp_path / "report"
    cli.main(["offline", *common, "--out", str(out)])
    assert not (out / "results.csv").exists()
    assert len(jobs.read(out / "evidence.jsonl")) == 4
    with pytest.raises(SystemExit):
        cli.main(["score", *common])
    assert "Incomplete D study" in capsys.readouterr().err
    cli.main(["run", *common, *mode, "--out", str(out)])
    assert len(jobs.read(home / "results/haiku.jsonl")) == 4 * 5 * 2 * 3
    with (out / "results.csv").open() as f:
        assert all(int(r["trials"]) == 12 for r in csv.DictReader(f))
    other = tmp_path / "rescore"
    cli.main(["score", *common, "--out", str(other)])
    for path in out.iterdir():
        assert path.read_bytes() == (other / path.name).read_bytes()
    listed = [*common, "--list", "BM25+check+cards", "--out", str(tmp_path / "cards")]
    with pytest.raises(SystemExit):
        cli.main(["run", *listed, *mode])
    assert "Run `cards` for these people first" in capsys.readouterr().err
    cli.main(["cards", *common, *mode])
    written = jobs.read(home / "cards/haiku.jsonl")
    asked = {n for e in p["replay"]["episodes"].values() for g in e["gave"] for n in g["names"]}
    assert {row["key"] for row in written} == {f"ellen/{name}" for name in asked}
    cli.main(["run", *listed, *mode])
    assert len(jobs.read(home / "results/haiku.jsonl")) == 4 * 6 * 2 * 3  # only the new list was asked
    blind = tmp_path / "blind"
    cli.main(["review", *common, "--size", "30", "--out", str(blind)])
    actual = {poke.prompt(**t["input"]) for t in chronicle.tasks(data) if "/native-30/" in t["key"]}
    prompts = jobs.read(blind / "prompts.jsonl")
    assert len(prompts) == 4 and all(set(row) == {"id", "prompt"} and row["prompt"] in actual for row in prompts)
    # Even a newly fingerprinted, hand-edited fixture cannot move ownership or restore an unsummarized episode.
    p["questions"][0]["right"] = ["Wrong"]
    with pytest.raises(ValueError, match="verified historical return"):
        chronology.load(p, "ellen", True)
    (home / "people/ellen.json").write_text(json.dumps({"person": p, "print": "old"}))
    with pytest.raises(ValueError, match="changed"):
        chronicle.cohort(["ellen"], home, True)


def test_blind_review_uses_one_draw_per_group_and_balances_positions(monkeypatch, tmp_path):
    workers = [f"Name {i}" for i in range(1000)]
    questions = [
        dict(
            id=f"dwayne-{n + 1:03}",
            text=f"Query {n}",
            kind="return",
            hint="thing",
            start=n,
            stratum="waiting" if n < 5 else "acted",
            right=[workers[n]],
        )
        for n in range(15)
    ]
    person = dict(today="2027-01-01", questions=questions, workers=workers, protocol={})
    person["views"] = {
        key: {"histories": dict.fromkeys(recall.ARMS, "conversation")} for key, _ in chronology.groups(person)
    }
    monkeypatch.setattr(chronicle, "cohort", lambda *args: {"dwayne": person})
    common = ["--people", "dwayne", "--experiment", "D", "--chat", "long", "--out", str(tmp_path)]
    cli.main(["review", *common, "--size", "10"])
    rows = jobs.read(tmp_path / "key.jsonl")
    assert Counter(r["names"].index(r["expected"]) * 3 // 10 for r in rows) == {0: 5, 1: 5, 2: 5}
    assert sorted(Counter(tuple(r["names"]) for r in rows).values()) == [5, 5, 5]
