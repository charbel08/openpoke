import re
import time
from functools import partial
from html import unescape

import pytest

from evals.overload import curve, jobs, make, poke, rehearse
from evals.overload.models import HAIKU, Ledger


@pytest.mark.parametrize(
    "text, contact, hint, thing, problem",
    [
        ("could you ask Dray Gardens about it", "Dray Gardens", None, None, None),
        ("could you ask them about it", "Dray Gardens", None, None, "leaves out the name"),
        ("could you ask Dray about it", "Dray Gardens", "contact", None, None),
        ("could you ask Dray about it", "Dray Gardens", "thing", None, "gives away the name"),
        ("about the wasps again please", None, "detail", "wasps nest", "gives away the thing"),
        ("ask the letting agent please", None, "thing", None, None),
        ("start a new agent please", None, "thing", None, "mentions how Poke works"),
        ("hi", None, "thing", None, "too short or too long"),
    ],
)
def test_faults(text, contact, hint, thing, problem):
    assert make.fault(text, contact, hint, thing) == problem


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    home = tmp_path_factory.mktemp("overload")
    (home / "cache").mkdir()
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("OVERLOAD_REHEARSAL_CACHE", str(home / "cache"))
        paid = partial(jobs.run, ledger=home / "spending.jsonl", cap=50, at_once=6, rehearse=rehearse.answer)
        make.build(["ellen"], paid, home / "build", home / "people")
        yield home, paid


def test_a_whole_person(made):
    home, _ = made
    person = curve.load(home / "people")["ellen"]
    assert len(person["workers"]) == len(set(person["workers"])) == make.LONGEST
    assert person["conversation"].startswith("<conversation_summary>")
    assert set(re.findall(r"\[SUCCESS\] (.*?):", unescape(person["conversation"]))) <= set(person["workers"])
    kinds = [q["kind"] for q in person["questions"]]
    assert all(kinds.count(kind) in (n, n - 1) for kind, n in make.NEED.items())
    for q in person["questions"]:
        assert len(q["right"]) == (q["kind"] != "new")
        assert not any(name.startswith("Errands") for name in q["right"])  # a worker with two topics proves nothing
        assert set(q["right"]) | set(q["lookalikes"]) <= set(person["workers"])
        if q["kind"] != "new" and "number" in q["text"]:  # the stand-in names each worker after its number
            assert q["right"][0].endswith(q["text"].split("number ")[1][:4])


def test_only_questions_that_both_checkers_agree_on(made):
    home, _ = made
    said = {}
    for name in ("check-sonnet", "check-other"):
        for row in jobs.read(home / "build" / f"{name}.jsonl"):
            for item in row["items"]:
                said.setdefault(item["id"], []).append(item["answer"])
    assert any("unclear" in answers for answers in said.values())
    for q in curve.load(home / "people")["ellen"]["questions"]:
        assert said[q["id"]] == ["new" if q["kind"] == "new" else "same"] * 2
    sheet = (home / "build" / "review.md").read_text()
    assert all(f"| {i} |" in sheet for i, answers in said.items() if "unclear" in answers)


def test_running_again_costs_nothing(made):
    home, paid = made
    before, person = Ledger.spent(home / "spending.jsonl"), (home / "people" / "ellen.json").read_text()
    make.build(["ellen"], paid, home / "build", home / "people")
    assert Ledger.spent(home / "spending.jsonl") == before
    assert (home / "people" / "ellen.json").read_text() == person


def test_the_test_finds_the_planted_errors(made):
    home, paid = made
    data = curve.load(home / "people")
    tasks = curve.tasks(data, ["10", "300"], 4, HAIKU)
    found = curve.table(data, paid(home / "results.jsonl", tasks, poke.route, HAIKU))
    assert curve.share(found["10"]) == pytest.approx(1 - rehearse.WRONG[10], abs=0.08)
    assert curve.share(found["300"]) == pytest.approx(1 - rehearse.WRONG[300], abs=0.12)


def test_the_cap_stops_a_run(made, tmp_path):
    home, _ = made
    tasks = curve.tasks(curve.load(home / "people"), ["1000"], 1, HAIKU)
    todo = partial(
        jobs.run,
        tmp_path / "r.jsonl",
        tasks,
        poke.route,
        HAIKU,
        tmp_path / "s.jsonl",
        at_once=4,
        rehearse=rehearse.answer,
    )
    with pytest.raises(SystemExit, match="could pass the cap"):
        todo(cap=0.02)
    saved = jobs.answers(tmp_path / "r.jsonl", tasks)
    assert 0 < len(saved) < len(tasks) and Ledger.spent(tmp_path / "s.jsonl") <= 0.02
    assert len(todo(cap=1)) == len(tasks)  # and it continues where it stopped
    assert len(jobs.read(tmp_path / "r.jsonl")) == len(tasks)


def _slow(body):
    time.sleep(0.1)
    return rehearse.answer(body)


def test_money_set_aside_for_others_does_not_end_a_run(made, tmp_path):
    """There is room for one request at its highest price, but not for eight at the same time."""
    home, _ = made
    tasks = curve.tasks(curve.load(home / "people"), ["10"], 1, HAIKU)
    rows = jobs.run(tmp_path / "r.jsonl", tasks, poke.route, HAIKU, tmp_path / "s.jsonl", 0.04, 8, _slow)
    assert len(rows) == len(tasks) and Ledger.spent(tmp_path / "s.jsonl") <= 0.04


def _no_chats(body):
    if "output_config" not in body and "[SUCCESS]" in str(body["messages"]):
        raise RuntimeError("no answer")
    return rehearse.answer(body)


def test_a_missing_chat_stops_the_build(made, tmp_path):
    home, _ = made
    for name in ("first", "live", "later", "names"):
        (tmp_path / f"{name}.jsonl").write_text((home / "build" / f"{name}.jsonl").read_text())
    paid = partial(jobs.run, ledger=tmp_path / "s.jsonl", cap=5, at_once=2, rehearse=_no_chats)
    with pytest.raises(SystemExit, match="1 of the chats failed"):
        make.build(["ellen"], paid, tmp_path, tmp_path / "people")
    assert not (tmp_path / "people").exists()


def _broken(body):
    raise RuntimeError("no answer")


def test_it_gives_up_when_everything_fails(made, tmp_path):
    home, _ = made
    tasks = curve.tasks(curve.load(home / "people"), ["10"], 1, HAIKU)
    with pytest.raises(SystemExit, match="10 requests failed in a row"):
        jobs.run(tmp_path / "r.jsonl", tasks, poke.route, HAIKU, tmp_path / "s.jsonl", 5, 2, _broken)
    assert len(jobs.read(tmp_path / "r.jsonl")) < 16 and not jobs.answers(tmp_path / "r.jsonl", tasks)


def test_an_answer_to_an_older_question_does_not_count(tmp_path):
    (tmp_path / "r.jsonl").write_text('{"key": "a", "print": "old"}\n{"key": "b", "print": "1", "error": "x"}\n')
    assert not jobs.answers(tmp_path / "r.jsonl", [{"key": "a", "print": "new"}, {"key": "b", "print": "1"}])
    assert jobs.answers(tmp_path / "r.jsonl", [{"key": "a", "print": "old"}])
