"""No provider calls. Reuse real manifests, renderers and score filters with tiny local cohorts."""

import csv
import json

import pytest

from evals.overload import __main__ as cli, audit, curve, jobs, models, padding, panels, plan, poke


@pytest.fixture
def data(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "HERE", tmp_path)
    monkeypatch.setattr(models, "count", lambda model, text: len(text) // 4)
    who = plan.group("development")[0]
    workers = [f"Topic {i:04}" for i in range(1000)]
    questions = []
    for kind, n in plan.NEED.items():
        for _ in range(n):
            i = len(questions)
            target = [] if kind == "new" else [workers[-1 if kind == "follow-up" else i]]
            questions.append(
                dict(
                    id=f"{who}-{i}",
                    kind=kind,
                    text=f"Any news on item {i}?",
                    right=target,
                    hint="test",
                    earlier="private handoff",
                    similar=workers[34:48],
                )
            )
    person = dict(
        person=who,
        history_version=jobs.HISTORY_VERSION,
        today="2027-01-01T10:00",
        questions=questions,
        workers=workers,
        conversation="[SUCCESS] Topic 0999: ready",
        requests={w: [["2026-01-01", "hello"]] for w in workers},
    )
    pages = panels.pages(person)
    person["filler"] = {f: padding.measure(workers, pages, f, models.HAIKU) for f in padding.FILLERS}
    directory = tmp_path / "rehearsal" / "people"
    directory.mkdir(parents=True)
    (directory / f"{who}.json").write_text(json.dumps(person))
    return {who: person}


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


@pytest.mark.parametrize(
    "selection, native, eligible",
    [
        (["--experiment", "B", "C"], ("10", *panels.B, "1000", *panels.C), panels.SAME),
        (["--experiment", "A", "C"], panels.A + panels.C, panels.A + panels.SAME),
        ([], panels.ARMS, panels.A + panels.SAME),
        (["--arms", "10", panels.B[0], panels.SAME[0]], ("10", panels.B[0], panels.SAME[0]), ("10", panels.SAME[0])),
    ],
)
def test_short_lists_follow_the_selected_experiments_or_arms(data, tmp_path, selection, native, eligible):
    person = next(iter(data.values()))
    person["questions"] = person["questions"][:1]
    args = cli.parser().parse_args(["score", *selection, "--list", "LRU", "--tries", "1", "--out", str(tmp_path)])
    with pytest.raises(ValueError, match="Incomplete study"):
        cli.run(args, tmp_path, data, None)
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert manifest["arms"] == [*native, *(f"{arm}, LRU" for arm in eligible)]


def test_repeating_b_does_not_enable_short_lists(tmp_path):
    args = cli.parser().parse_args(["score", "--experiment", "B", "B", "--list", "LRU"])
    with pytest.raises(ValueError, match="Short lists only work in A"):
        cli.run(args, tmp_path, {}, None)


def test_replay_only_the_requested_person_arms_attempts_and_fingerprints(data, tmp_path, monkeypatch, capsys):
    who = next(iter(data))
    tasks = curve.tasks(data, ["10", "1000"], 3, models.HAIKU)
    log = tmp_path / "rehearsal/results/haiku.jsonl"
    good = [dict(key=t["key"], print=t["print"], gave_to=[]) for t in tasks]
    stale = [dict(row, print="stale", gave_to=["Fresh"]) for row in good]
    write(log, good + stale + [dict(key="missing/30/3", print="old", gave_to=[])])
    out = tmp_path / "subset"
    args = ["--people", who, "--rehearse", "--out", str(out), "--arms", "10", "--tries", "1"]
    monkeypatch.setattr(poke, "route", lambda **kwargs: pytest.fail("must only reuse existing answers"))
    cli.main(["run", "--cap", "1", *args])
    with (out / "results.csv").open() as f:
        results = list(csv.DictReader(f))
    assert sum(int(r["trials"]) for r in results) == 30
    assert all(r["arm"] == "10" and float(r["accuracy"]) == 0 for r in results)
    before = (out / "results.csv").read_bytes()
    cli.main(["score", *args])
    assert (out / "results.csv").read_bytes() == before
    for tries, said in (("2", "describes another study"), ("0", "Choose 1 to 3 tries"), ("4", "Choose 1 to 3 tries")):
        with pytest.raises(SystemExit):
            cli.main(["score", *args, "--tries", tries])
        assert said in capsys.readouterr().err

    # The same job keys for a different conversation must never be scored.
    data[who]["conversation"] = "A genuinely different transcript"
    (tmp_path / "rehearsal/people" / f"{who}.json").write_text(json.dumps(data[who]))
    with pytest.raises(SystemExit):
        cli.main(["score", *args, "--out", str(tmp_path / "changed")])
    assert not (tmp_path / "changed/results.csv").exists()


def test_empty_or_partial_runs_never_emit_an_estimate(data, tmp_path):
    tasks = curve.tasks(data, ["10"], 1, models.HAIKU)
    rows = [dict(key=t["key"], print=t["print"], gave_to=[]) for t in tasks]
    log = tmp_path / "rehearsal/results/haiku.jsonl"
    write(log, [*rows[:-1], dict(rows[-1], error="failed")])
    with pytest.raises(SystemExit):
        cli.main(
            [
                "score",
                "--people",
                next(iter(data)),
                "--rehearse",
                "--arms",
                "10",
                "--tries",
                "1",
                "--out",
                str(tmp_path / "report"),
            ]
        )
    assert not (tmp_path / "report/results.csv").exists()
    write(log, rows + rows[:1])
    with pytest.raises(ValueError, match="Duplicate"):
        jobs.answers(log, tasks)


def test_blinded_review_uses_actual_prompt_validates_ids_and_never_filters(data, tmp_path):
    audit.review(data, tmp_path)
    prompts = jobs.read(tmp_path / "prompts.jsonl")
    person = next(iter(data.values()))
    exact = {poke.prompt(**panels.panel(person, q, "10", 1)) for q in person["questions"]}
    assert {row["prompt"] for row in prompts} == exact
    assert all(set(row) == {"id", "prompt"} and "private handoff" not in row["prompt"] for row in prompts)
    votes = [dict(id=k["id"], answer=k["expected"]) for k in jobs.read(tmp_path / "key.jsonl")]
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    write(a, votes)
    write(b, [dict(votes[0], answer="AMBIGUOUS"), *votes[1:]])
    results = audit.review(data, tmp_path, [a, b])
    assert results[0]["any_ambiguous"] == results[0]["disagreement"] == 1
    assert results[0]["unanimous_correct"] == 14
    assert len(person["questions"]) == 30
    write(b, votes[1:] + [votes[1]])
    with pytest.raises(ValueError, match="exactly once"):
        audit.review(data, tmp_path, [a, b])


def test_offline_design_and_baseline_diagnostics(data, tmp_path):
    who = next(iter(data))
    data[who]["questions"] = [data[who]["questions"][i] for i in (0, 15, -1)]
    audit.offline(data, tmp_path, 1, True)
    with (tmp_path / "fixed.csv").open() as f:
        assert len({row["unchanged_dispatch_accuracy"] for row in csv.DictReader(f)}) == 1
    with (tmp_path / "baselines.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 3 * len(panels.A)
    assert all(row["last_visible"] == "1.0" for row in rows if row["kind"] == "follow-up")
    assert all(not row["bm25_at10"] for row in rows if row["kind"] == "new")
    assert not (tmp_path / "effects.csv").exists()
    with (tmp_path / "design.csv").open() as f:
        gaps = {row["arm"]: row["largest_length_gap"] for row in csv.DictReader(f)}
    assert all(0 <= float(gaps[arm]) <= padding.CLOSE for arm in panels.B) and not gaps["10"]
    first = data[who]["questions"][0]["id"]
    data[who]["filler"]["prose"]["pages"][f"{first}/1"]["tokens"] *= 0.6  # as short as equal word counts were
    audit.offline(data, tmp_path, 1, True)
    with (tmp_path / "exclusions.csv").open() as f:
        assert [r["arm"] for r in csv.DictReader(f) if "not as long" in r["reason"]] == ["10, prose"]


def test_frozen_history_from_before_delayed_dispatches_is_refused(data, tmp_path):
    who = next(iter(data))
    del data[who]["history_version"]
    (tmp_path / "rehearsal/people" / f"{who}.json").write_text(json.dumps(data[who]))
    with pytest.raises(ValueError, match="outdated"):
        cli.cohort(tmp_path / "rehearsal", [who])


@pytest.mark.parametrize("command", [["score", "--experiment", "B"], ["offline"]])
def test_missing_filler_pages_gives_rebuild_guidance(data, tmp_path, capsys, command):
    who = next(iter(data))
    data[who]["filler"]["prose"] = {"ratio": 1.5, "tokens": 100, "list_tokens": 100}
    (tmp_path / "rehearsal/people" / f"{who}.json").write_text(json.dumps(data[who]))
    with pytest.raises(SystemExit) as stopped:
        cli.main([*command, "--people", who, "--rehearse"])
    assert stopped.value.code == 2
    error = capsys.readouterr().err
    assert who in error and "rebuild" in error


def _two_calls():
    ledger = models.Line.ledger
    token = ledger.reserve(0.01, models.HAIKU)
    ledger.settle(token, 0.01, 0.01, models.HAIKU, {})
    models.Line.used["calls"] = 1
    ledger.reserve(0.10, models.HAIKU)
    raise AssertionError("No capacity for the second call")


def test_mid_chat_refusal_does_not_automatically_rebuy_the_prefix(tmp_path):
    task = dict(key="q", input={}, print="test")
    ledger = tmp_path / "ledger.jsonl"
    with pytest.raises(SystemExit, match="partial job"):
        jobs.run(tmp_path / "trials.jsonl", [task], _two_calls, models.HAIKU, ledger, 0.1, at_once=2)
    assert models.Ledger.spent(ledger) == pytest.approx(0.01)


def _echo(n):
    return {"n": n}


def test_a_resume_never_buys_what_another_run_has_just_saved(tmp_path, monkeypatch):
    tasks = [dict(key=f"q{n}", input={"n": n}, print="test") for n in range(3)]
    trials, lock = tmp_path / "trials.jsonl", jobs.fcntl.flock

    def resume():
        return jobs.run(trials, tasks, _echo, models.HAIKU, tmp_path / "ledger.jsonl", 1, at_once=2, rehearse=print)

    def beaten_to_it(*args):  # the other run does everything just before this one gets the lock
        monkeypatch.setattr(jobs.fcntl, "flock", lock)
        resume()
        return lock(*args)

    monkeypatch.setattr(jobs.fcntl, "flock", beaten_to_it)
    assert {row["n"] for row in resume().values()} == {0, 1, 2}
    assert len(jobs.read(trials)) == 3  # each bought once, so the file still loads


@pytest.mark.parametrize("command", ["make", "run"])
def test_explicit_mode_and_valid_budget_required(command):
    with pytest.raises(SystemExit):
        cli.main([command, "--cap", "1"])
    with pytest.raises(SystemExit):
        cli.main([command, "--rehearse", "--cap", "nan"])
