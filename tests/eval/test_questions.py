"""Does each question have one right answer that we can be sure of?"""

import json
import re
from collections import Counter
from functools import partial
from html import unescape

import pytest

from evals.overload import curve, jobs, make, padding, panels, plan, poke, rehearse, short
from evals.overload.models import HAIKU, OTHER, SONNET


@pytest.fixture(scope="module")
def plans():
    return {who: plan.plan(who) for who in plan.group("development")}


def test_groups_do_not_overlap():
    groups = [plan.group(name) for name in ("test", "reserve", "development")]
    assert [len(ids) for ids in groups] == [10, 10, 5]
    assert sorted(sum(groups, [])) == sorted(plan.group("all")) and len(set(sum(groups, []))) == 25


def test_the_same_plan_every_time(plans):
    assert all(plan.plan(who) == made for who, made in plans.items())


def test_every_topic_is_a_different_job_and_in_order(plans):
    for made in plans.values():
        topics = made["topics"]
        assert len({t["job"] for t in topics}) == len(topics) == plan.TOPICS
        assert [t["at"] for t in topics] == sorted({t["at"] for t in topics})
        assert topics[-1]["beat"] == "waiting" and topics[-1]["contact"]
        # Poke promises a draft before it contacts anyone, so work for others is never simply done
        assert all((t["beat"] == "done") == (t["who"] == "nobody") for t in topics if "beat" in t)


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
def test_a_badly_made_task_is_rejected(text, contact, hint, thing, problem):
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


def test_one_whole_person_from_plan_to_questions(made):
    home, _ = made
    person = curve.load(home / "people")["ellen"]
    assert person["history_version"] == jobs.HISTORY_VERSION
    assert len(person["workers"]) == len(set(person["workers"])) == make.LONGEST
    assert person["conversation"].startswith("<conversation_summary>")
    assert set(re.findall(r"\[SUCCESS\] (.*?):", unescape(person["conversation"]))) <= set(person["workers"])
    assert Counter(q["kind"] for q in person["questions"]) == make.NEED
    assert Counter(q["hint"] for q in person["questions"] if q["kind"] == "new") == {"contact": 5, "thing": 5}
    assert {k: sum(v.values()) for k, v in person["selection"]["by_kind"].items()} == plan.WRITE
    assert set(person["requests"]) == set(person["workers"])
    for filler in padding.FILLERS:
        measured = person["filler"][filler]
        assert measured["pages"].keys() == panels.pages(person).keys() and len(measured["pages"]) == 90
        assert all(padding.gap(measured, page) <= padding.CLOSE for page in measured["pages"])
        assert min(p["ratio"] for p in measured["pages"].values()) > 1.1  # a name is more tokens than a word
    for log in person["requests"].values():
        assert log and all(at < person["today"] and text for at, text in log)
        assert log == sorted(log, key=lambda pair: pair[0])
    for q in person["questions"]:
        assert len(q["right"]) == (q["kind"] != "new")
        assert not any(name.startswith("Errands") for name in q["right"])  # a worker with two topics proves nothing
        assert set(q["right"]) | set(q["similar"]) <= set(person["workers"])
        assert set(q["right"]).isdisjoint(q["similar"])
        assert len(set(q["similar"])) == len(q["similar"])
        if q["kind"] != "new" and "number" in q["text"]:  # the stand-in names each worker after its number
            assert q["right"][0].endswith(q["text"].split("number ")[1][:4])


def test_only_questions_that_both_checkers_agree_on(made):
    home, _ = made
    said = {}
    audit = json.loads((home / "build" / "selection-ellen.json").read_text())
    for name in ("check-sonnet-1", "check-other-1"):
        for row in jobs.read(home / "build" / f"{name}.jsonl"):
            for item in row["items"]:
                said.setdefault(item["id"], []).append(item["answer"])
    assert any("unclear" in answers for answers in said.values())
    label = {q["id"]: q["checks"][SONNET]["id"] for q in audit["questions"] if q["checks"]}
    for q in curve.load(home / "people")["ellen"]["questions"]:
        assert said[label[q["id"]]] == ["new" if q["kind"] == "new" else "same"] * 2
    # Short, all different, and in an order that says nothing about the kind of question
    assert set(label.values()) == {f"q{n}" for n in range(1, len(label) + 1)}
    kinds = [k for _, k in sorted((int(label[q["id"]][1:]), q["kind"]) for q in audit["questions"] if q["checks"])]
    assert sum(a != b for a, b in zip(kinds, kinds[1:])) > 10
    for candidate in audit["questions"]:
        if candidate["result"] == "kept":
            assert set(candidate["checks"]) == {SONNET, OTHER}
            assert all(a["earlier"] == (candidate["topic"] or "") for a in candidate["checks"].values())
    sheet = (home / "build" / "review.md").read_text()
    assert all(f"| {i} |" in sheet for i, answers in said.items() if "unclear" in answers)


def test_a_task_that_two_workers_have_is_not_asked_about(tmp_path):
    """Poke passed task 1 on after a report, and gave task 2 to a worker without a name as well."""
    builder = make.Builder([], None, tmp_path, tmp_path / "out")
    topics = [{"id": str(n), "at": f"2026-01-01T1{n}:00", "beat": "done"} for n in range(3)]
    builder.asked["ellen"] = [
        dict(id=f"q{n}", set=1, topic=str(n), kind="return", hint="thing", similar=[]) for n in range(3)
    ]
    builder.text["ellen"] = {i: {"text": f"Text {i}"} for i in ("0", "1", "2", "q0", "q1", "q2")}
    for n in range(3):
        builder.checked[f"q{n}"] = {m: dict(answer="same", earlier=str(n), id="x") for m in (SONNET, OTHER)}
    handed = [("0", ["A"]), ("1", ["B"]), ("1", ["C"]), ("2", ["D", " "])]
    gave = [
        dict(topic=t, names=names, instructions=["Do it"] * len(names), at="2026-01-01T12:00") for t, names in handed
    ]
    builder.named, builder.chats = {}, {"ellen": {"gave": gave, "conversation": ""}}
    builder.plans["ellen"] = {"topics": topics, "asks": builder.asked["ellen"]}
    data = builder._select("ellen", builder.plans["ellen"])
    assert [q["result"] for q in builder.asked["ellen"]] == ["kept", "no single worker", "no single worker"]
    assert data["workers"] == ["A", "B", "C", "D"]  # Poke made C too, so it is on the list


def test_the_checks_find_mistakes_planted_on_purpose(made):
    home, paid = made
    data = curve.load(home / "people")
    tasks = curve.tasks(data, ["10", "300"], 4, HAIKU)
    found = curve.table(data, paid(home / "results.jsonl", tasks, poke.route, HAIKU))
    assert curve.share(found["10"]) == pytest.approx(1 - rehearse.WRONG[10], abs=0.08)
    assert curve.share(found["300"]) == pytest.approx(1 - rehearse.WRONG[300], abs=0.12)


def test_the_published_tasks_belong_to_the_published_people():
    """Anyone can build the small D from a fresh checkout."""
    for who in plan.group("test"):
        person, frozen = short.source(who), curve.load(short.SOURCE / "people")[who]
        assert [task["id"] for task in person["tasks"]] == [t["id"] for t in plan.plan(who)["topics"]]
        assert sum("reports" in task for task in person["tasks"]) == plan.LIVE
        doing = {name: task for task in person["tasks"] for name in task["workers"]}
        for q in frozen["questions"]:
            if q["kind"] == "return":
                assert doing[q["right"][0]]["text"] == q["earlier"]
        assert len(short.summarized(person, short.chat(person))) >= 2 * short.QUOTA["acted"]
        other = short.source("imani" if who != "imani" else "marcus")
        for tasks in (person["tasks"][:-1], other["tasks"]):
            with pytest.raises(ValueError, match="incomplete, or not from the same build"):
                short.chat({**person, "tasks": tasks})
