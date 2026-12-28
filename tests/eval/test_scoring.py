"""Is each answer graded correctly, and do the published results come out again?"""

import csv
import json

import pytest

from evals.overload import __main__ as cli, curve, jobs, models, padding, panels, plan, poke, rules
from evals.overload.models import HAIKU, SONNET, Line
from helpers import MOMENT, hand, say, tasks_for


@pytest.mark.parametrize(
    "right, gave_to, outcome",
    [
        (["A"], ["A"], "right"),
        (["A"], ["A", "A"], "right"),
        (["A"], ["New"], "duplicate"),
        (["A"], ["B"], "wrong worker"),
        (["A"], ["B", "New"], "wrong worker"),
        (["A"], ["A", "B"], "right plus extra"),
        (["A"], [], "no worker"),
        ([], ["New"], "right"),
        ([], ["B"], "wrong worker"),
        ([], ["New", "Newer"], "right plus extra"),
        ([], [], "no worker"),
        (["A"], [""], "no worker"),  # a blank name is nobody
        ([], [" \n"], "no worker"),
        (["A"], ["A", ""], "right plus extra"),
        ([], ["New", " "], "right plus extra"),
    ],
)
def test_each_kind_of_answer_gets_the_right_mark(right, gave_to, outcome):
    assert curve.mark(right, ["A", "B"], gave_to) == outcome


def test_scores_come_from_the_saved_answers(data):
    rows = {
        "p-1/10/1": {"gave_to": ["Task 0007"]},
        "p-2/10/1": {"gave_to": ["Something new"]},
        "p-1/1000/1": {"gave_to": ["Task 0010"]},
        "p-2/1000/1": {"gave_to": ["Something new"]},
    }
    found = curve.table(data, rows)
    assert curve.share(found["10"]) == 1 and curve.share(found["1000"]) == 0.5
    assert curve.share(found["1000"], "wrong worker") == 0.5
    assert curve.change(found["10"], found["1000"]) == (-0.5, None, None)


def test_the_range_comes_from_whole_people():
    """Twenty answers from one person say no more than one, if they all go the same way."""
    before = {who: {(f"{who}{n}", 1): "right" for n in range(20)} for who in "abcd"}
    after = {who: {(f"{who}{n}", 1): "right" if who != "a" else "duplicate" for n in range(20)} for who in "abcd"}
    middle, low, high = curve.change(before, after)
    assert (middle, high) == (-0.25, 0) and low <= -0.5


def test_work_handed_over_later_still_counts(model):
    seen, script = model
    script.extend([[say("One moment.")], [hand("New one"), hand("A")]])
    assert poke.route("chase it", MOMENT, "", ["A"])["gave_to"] == ["New one", "A"]
    assert len(seen) == 2


def test_never_handing_over_is_an_answer(model):
    model[1].extend([[say("Which one?")], []])
    assert poke.route("chase it", MOMENT, "", ["A"])["gave_to"] == []


def test_a_failed_request_is_an_error(model, monkeypatch):
    def broken(body):
        raise RuntimeError("no credit")

    monkeypatch.setattr(Line, "rehearse", staticmethod(broken))
    with pytest.raises(RuntimeError, match="no credit"):
        poke.route("chase it", MOMENT, "", ["A"])


LRU, WORDS, BOTH, CHECK = "LRU", "BM25", "LRU+BM25", "LRU+BM25+check"


def test_a_cut_off_answer_is_not_scored(data):
    arm = f"1000, {CHECK}"
    row = dict(gave_to=["Task 0007"], checked=[dict(name="Lamp chaser", shown=["Task 0007"])], stop_reason="refusal")
    assert curve.table(data, {f"p-1/{arm}/1": row})[arm]["p"]["p-1", 1] == "right"
    for trial, change in (
        ("1000", {}),
        (arm, {"checked": []}),
        (arm, {"checked": [dict(name="Lamp chaser", shown=["Missing"])]}),
        (arm, {"stop_reason": "unknown"}),
        (arm, {"post_handoff_stop_reason": "max_tokens"}),
    ):
        with pytest.raises(ValueError, match="Invalid stopped trial"):
            curve.table(data, {f"p-1/{trial}/1": {**row, **change}})


def test_the_report_compares_the_lists(data, tmp_path, capsys):
    """Every name and LRU lose the old task when there are 1,000 workers."""
    rows = {}
    for key in tasks_for(data, [*panels.A, *panels.SAME, *panels.SHORT]):
        q, arm, _ = key.split("/")
        right = {"p-1": "Task 0007", "p-draft-1": "Task 0998", "p-draft-2": "Task 0999"}.get(q, "Plumber")
        rows[key] = {"gave_to": ["Second lamp" if q == "p-1" and arm in ("1000", f"1000, {LRU}") else right]}
    curve.report(curve.table(data, rows), data, tmp_path, "test")
    with (tmp_path / "effects.csv").open() as file:
        effects = {(r["kind"], r["contrast"]): float(r["change"]) for r in csv.DictReader(file)}
    assert effects["return", "1000 minus 10"] == effects["return", f"{LRU}: 1000 minus 10"] == -1
    assert effects["return", f"{BOTH}: 1000 minus 10"] == 0
    assert effects["return", f"1000, {BOTH} minus 1000"] == effects["return", f"1000, {BOTH} minus 1000, {LRU}"] == 1
    assert effects["return", f"1000, {WORDS} minus 1000, {LRU}"] == 1
    assert effects["return", f"1000, {BOTH} minus 1000, {WORDS}"] == 0
    assert effects["draft", f"all available, same message, {BOTH} minus all available, same message"] == 0
    shown = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert ["average", "Every", "name", "100%", "100%", "100%", "100%", "50%"] in shown  # old and new tasks
    assert ["average", BOTH, *["100%"] * 5] in shown
    assert all(name in (tmp_path / "lists.svg").read_text() for name in ("Every name", *panels.LISTS))
    assert "BM25 shows up to 10 matches" in (tmp_path / "lists.svg").read_text()


@pytest.fixture
def saved_run(monkeypatch, tmp_path):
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


def test_empty_or_partial_runs_never_emit_an_estimate(saved_run, tmp_path):
    tasks = curve.tasks(saved_run, ["10"], 1, models.HAIKU)
    rows = [dict(key=t["key"], print=t["print"], gave_to=[]) for t in tasks]
    log = tmp_path / "rehearsal/results/haiku.jsonl"
    write(log, [*rows[:-1], dict(rows[-1], error="failed")])
    with pytest.raises(SystemExit):
        cli.main(
            [
                "score",
                "--people",
                next(iter(saved_run)),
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


def test_replay_only_the_requested_person_arms_attempts_and_fingerprints(saved_run, tmp_path, monkeypatch, capsys):
    who = next(iter(saved_run))
    tasks = curve.tasks(saved_run, ["10", "1000"], 3, models.HAIKU)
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
    saved_run[who]["conversation"] = "A genuinely different transcript"
    (tmp_path / "rehearsal/people" / f"{who}.json").write_text(json.dumps(saved_run[who]))
    with pytest.raises(SystemExit):
        cli.main(["score", *args, "--out", str(tmp_path / "changed")])
    assert not (tmp_path / "changed/results.csv").exists()


@pytest.mark.parametrize(
    "changed",
    [
        "agents/interaction_agent/agent.py",
        "agents/interaction_agent/system_prompt.md",
        "services/execution/shortlist.py",
    ],
)
def test_published_answers_only_match_the_verified_server(tmp_path, monkeypatch, changed):
    for source in [*jobs.SERVER.rglob("*.py"), *jobs.SERVER.rglob("*.md")]:
        copy = tmp_path / source.relative_to(jobs.SERVER)
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(source.read_bytes())
    monkeypatch.setattr(jobs, "SERVER", tmp_path)
    assert jobs.openpoke.__wrapped__() == jobs.ORIGINAL
    path = tmp_path / changed
    if changed == "agents/interaction_agent/agent.py":
        # The dry run has no ampersand in the user message. This edit changes real prompts.
        path.write_text(path.read_text().replace("body = latest_text.strip()", "body = escape(latest_text.strip())"))
    else:
        path.write_text(path.read_text() + "\n# changed\n")
    assert jobs.openpoke.__wrapped__() != jobs.ORIGINAL


@pytest.mark.parametrize(
    "asked, published",
    [
        (["--people", "test"], "test"),
        (["--experiment", "D", "--chat", "short"], "d-short"),
    ],
    ids=["A to C", "D, short chat"],
)
def test_the_published_results_come_out_again(tmp_path, asked, published):
    """Fails after any change to the app that Poke could notice. The questions then have to be asked again."""
    cli.main(["score", *asked, "--out", str(tmp_path)])
    folder = cli.HERE / "example" / published
    tables = {p.name for p in tmp_path.iterdir()} & {p.name for p in folder.iterdir()}
    assert {"results.csv", "effects.csv", "curves.svg"} <= tables
    for name in tables:
        assert (tmp_path / name).read_bytes() == (folder / name).read_bytes()


def test_fake_pokes_with_known_habits_are_told_apart(tmp_path):
    """Every fake Poke gets the panels a paid run would send, and is graded by the same code. A habit scores nothing where
    its only source is gone. The fakes just match words, so how much they get right elsewhere depends on the messages."""
    data = {who: person for who, person in curve.load(cli.HERE / "people").items() if who in plan.group("development")}
    tasks = curve.tasks(data, list(panels.C), 3, models.HAIKU)
    score = {}
    for name, rule in rules.RULES.items():
        rows = {t["key"]: {"gave_to": [rule(t["input"])]} for t in tasks}
        found = curve.table(data, rows)
        score[name] = {arm: curve.share(found[arm]) for arm in panels.C}
        _, effects = curve.report(found, data, tmp_path / name, "test")
        score[name]["effects"] = {e["contrast"]: e["change"] for e in effects if e["experiment"] == "C"}
    for size, (both, chat, listed, neither) in panels.MIXED.items():
        same = f"{size}, same message"
        position, latest = score["last listed"], score["latest report"]
        assert max(position[a] for a in (both, chat, listed, neither, same)) < 0.25
        assert latest[same] == 1 and latest[both] == latest[listed] == 0
        only_list, only_chat, uses_both = score["list only"], score["chat only"], score["list and chat"]
        assert only_list[both] == only_list[listed] > 0.9 and only_list[chat] == only_list[same] == 0
        assert only_chat[both] == only_chat[chat] > 0.9 and only_chat[listed] == 0 and only_chat[same] == 1
        assert min(uses_both[a] for a in (both, chat, same)) > 0.6 and uses_both[listed] > 0.6
        assert all(rule[neither] == 0 for rule in score.values())
        assert only_list["effects"][f"{size}: chat benefit when listed"] == 0
        assert only_chat["effects"][f"{size}: list benefit with the task in the chat"] == 0
        replaces = f"{size}: how far one replaces the other"  # 1 if either is as good as both, 0 if only one is used
        assert uses_both["effects"][replaces] > 0.6
        assert only_list["effects"][replaces] == only_chat["effects"][replaces] == 0
    splits = json.dumps((tmp_path / "last listed" / "memory.csv").read_text())
    assert "position,start" in splits and "10 or more" in splits


def test_costs_use_the_real_prices():
    assert models.price(HAIKU, {"input_tokens": 50_000, "output_tokens": 1000}) == pytest.approx(0.0055)
    assert models.price(
        HAIKU,
        {
            "input_tokens": 0,
            "cache_creation_input_tokens": 10_000,
            "cache_read_input_tokens": 80_000,
            "output_tokens": 0,
        },
    ) == pytest.approx(0.00205)
    assert models.price(
        HAIKU, {"input_tokens": 1000, "cache_read_input_tokens": 100_000, "output_tokens": 1000}
    ) == pytest.approx(5 * (0.0001 + 0.001 + 0.0005))
    assert models.price(SONNET, {"input_tokens": 200_000, "output_tokens": 1000}) == pytest.approx(0.41)
    assert models.price(
        SONNET, {"input_tokens": 0, "cache_read_input_tokens": 1_000_000, "output_tokens": 0}
    ) == pytest.approx(0.1)


def test_a_run_stops_before_it_goes_over_the_budget(model):
    seen, script = model
    script.append([hand("A")])
    Line.ledger.total.value = 99.9999
    with pytest.raises(RuntimeError, match="OverBudget"):
        poke.route("chase it", MOMENT, "", ["A"])
    assert not seen
