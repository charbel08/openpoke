"""Public benchmark commands, matched prompts, and exact dispatch outcomes."""

import csv
import json
from xml.etree import ElementTree

import pytest

from evals.overload import live
from evals.overload.__main__ import configuration, main, parser
from evals.overload.experiment import ORACLES, PADDED, grade, plan, prepare, world_for
from evals.overload.padding import count, render
from evals.overload.runner import read_answers


def task(**changes):
    cfg = configuration(parser().parse_args(["offline", "--cases", "choir", "--sizes", "1000"]))
    return plan({**cfg, **changes})[0]


def test_oracles_hold_the_owner_in_place_and_match_length_without_new_candidates():
    full, world, _, _ = prepare(task(conditions=["high"]))
    rows = {}
    for method in ORACLES:
        row, panel_world, names, roster = prepare(task(conditions=["high"], methods=[method]))
        assert panel_world == world and row["hit"] == int(method != "hidden")
        assert row["visible"] == len(set(names)) == (1 if method == "oracle-only" else 10)
        assert row["owner_slot"] == (names.index(world.owner) + 1 if world.owner in names else None)
        if method in PADDED:
            assert roster.count("<agent") == 10
            assert row["roster_units"] == full["roster_units"]
            tag = render([world.owner])
            before = render(w.name for w in world.workers).partition(tag)[0]
            assert count(before) == count(roster.partition(tag)[0])
        else:
            assert roster == render(names)
        rows[method] = row, names
    random = rows["oracle-random"][1]
    hard = rows["oracle-hard"][1]
    assert rows["short"][1] == rows["padded"][1] == rows["padded-prose"][1]
    assert random.index(world.owner) == hard.index(world.owner)
    assert set(hard) == {world.owner, *world.hard}
    assert prepare(task(methods=["oracle-only"]))[2] == [world.owner]


def test_random_draws_follow_identity_and_shuffle_changes_only_order():
    def identities(condition):
        _, world, names, _ = prepare(task(methods=["random"], conditions=[condition]))
        ids = {w.name: w.uid for w in world.workers}
        return [ids[n] for n in names]

    for condition in ("recent", "generic", "high", "pos100", "shuffle"):
        assert identities(condition) == identities("reference")
    original = world_for(task())
    shuffled = world_for(task(conditions=["shuffle"]))
    assert shuffled.workers != original.workers and set(shuffled.workers) == set(original.workers)
    smaller = set(world_for(task(sizes=[100])).workers)
    assert tuple(w for w in shuffled.workers if w in smaller) == world_for(task(
        conditions=["shuffle"], sizes=[100])).workers
    long = world_for(task(conditions=["long"]))
    assert long.conversation.endswith(original.conversation) and long.workers == original.workers
    assert long.query == original.query and len(long.conversation) > len(original.conversation)


def test_repeats_keep_the_prompt_and_new_tasks_skip_inapplicable_controls():
    cfg = configuration(parser().parse_args(["live", "--out", "unused", "--model", "stub",
                                              "--cap", "1", "--max-call-cost", ".1"]))
    tasks = plan({**cfg, "cases": ["choir", "orchid"], "sizes": [100], "repeats": 2,
                  "methods": ["full", *ORACLES], "conditions": ["reference", "pos0", "generic"]})
    new = [t for t in tasks if t["kind"] == "new"]
    assert len(new) == 2 and all(t["listed"] == "reference/100/full" for t in new)
    assert {t["try"] for t in new} == {1, 2}
    assert len({prepare(t)[0]["prompt_id"] for t in new}) == 1
    assert all(prepare(t)[0]["hit"] is None for t in new)
    existing = world_for(new[0]).workers[0].name
    assert grade(new[0], {"gave_to": [existing]})["mark"] == "wrong"
    assert grade(new[0], {"gave_to": ["New project"]})["correct"] == 1


def test_a_duplicate_is_never_correct_and_paid_arms_are_mixed():
    cfg = configuration(parser().parse_args(["live", "--out", "unused", "--model", "stub", "--experiment", "A",
                                              "--cap", "1", "--max-call-cost", ".1"]))
    tasks = plan({**cfg, "cases": ["bakery"]})
    marks = {name: grade(tasks[0], {"gave_to": [name]}) for name in ("Somebody New", world_for(tasks[0]).owner)}
    assert [(g["mark"], g["correct"]) for g in marks.values()] == [("duplicate", 0), ("right", 1)]
    sizes = [t["size"] for t in tasks]
    assert sorted(sizes) == cfg["sizes"] and sizes != cfg["sizes"]


def test_saved_sweep_rebuilds_and_refuses_incompatible_settings(tmp_path):
    args = ["offline", "--out", str(tmp_path), "--cases", "bakery", "--seeds", "7",
            "--sizes", "1000", "5", "--methods", "full", "random", *(m for m in ORACLES if m != "hidden")]
    main(args)
    rows = read_answers(tmp_path / "trials.jsonl")
    assert len(rows) == 2 * (2 + len(ORACLES) - 1)
    sample = next(r for r in rows if r["size"] == 1000 and r["method"] == "random")
    assert sample["hit"] == .01 and sample["sample_hit"] in (0, 1)
    chart = tmp_path / "curves.svg"
    original = chart.read_bytes()
    assert "Owner inclusion" in ElementTree.fromstring(original)[0].text
    main(["report", str(tmp_path)])
    assert chart.read_bytes() == original
    comparisons = list(csv.DictReader((tmp_path / "contrasts.csv").read_text().splitlines()))
    assert {c["method"] for c in comparisons if c["comparison"] == "oracle"} == {
        "oracle-only", "oracle-hard"}
    with pytest.raises(SystemExit):
        main(args + ["--top-k", "3"])


def test_partial_live_results_retry_and_score_against_hidden_workers(tmp_path, monkeypatch):
    def fake_execute(path, tasks, version, *_):
        trial = next(t for t in tasks if t["size"] == 1000)
        row, world, names, _ = prepare(trial)
        assert world.owner not in names
        row.update(version=version, cost=.01)
        with path.open("w") as stream:
            print(json.dumps(dict(row, error="timeout", unknown_cost=.1)), file=stream)
            print(json.dumps(dict(row, gave_to=[world.owner])), file=stream)

    monkeypatch.setattr(live, "execute", fake_execute)
    args = ["live", "--out", str(tmp_path), "--model", "stub", "--cap", "1", "--max-call-cost", ".1",
            "--cases", "bakery", "--sizes", "5", "1000", "--methods", "recency", "--top-k", "1"]
    main(args + ["--dry-run"])
    assert not list(tmp_path.iterdir())
    main(args)
    missing, done = csv.DictReader((tmp_path / "curves.csv").read_text().splitlines())
    assert missing["score"] == "" and missing["errors"] == "1"
    assert done["shown"] == "0" and done["score"] == "1.0" and done["capacity"] == ""


def test_optional_vectors_use_query_and_names_only(tmp_path):
    t = task(sizes=[5], methods=["embedding"], top_k=1, vectors=str(tmp_path / "vectors.json"))
    w = world_for(t)
    vectors = {worker.name: [0, 1] for worker in w.workers}
    vectors[w.query] = vectors[w.workers[-1].name] = [3, 0]
    (tmp_path / "vectors.json").write_text(json.dumps(vectors))
    assert prepare(t)[2] == [w.workers[-1].name]


def test_optional_local_tokenizer_matches_exact_roster_count(tmp_path):
    tokenizers = pytest.importorskip("tokenizers")
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel({"?": 0}, unk_token="?"))
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.WhitespaceSplit()
    path = str(tmp_path / "tokenizer.json")
    tokenizer.save(path)
    padded = prepare(task(methods=["padded"], tokenizer=path))[0]
    full = prepare(task(tokenizer=path))[0]
    assert padded["roster_units"] == full["roster_units"] == 5000
