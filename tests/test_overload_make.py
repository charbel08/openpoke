import json
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from functools import partial
from html import unescape
from pathlib import Path

import pytest

from evals.overload import __main__ as cli
from evals.overload import chronicle, curve, jobs, make, models, padding, panels, plan, poke, rehearse, short
from evals.overload.models import HAIKU, OTHER, SONNET, Ledger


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


MAIL = "To: Dray Gardens\nSubject: Hedge\n\nHello, could you cut the hedge at home next week? Any morning is fine."


@pytest.mark.parametrize(
    "beat, report, reply, second, problem",
    [
        ("draft", MAIL, "send it", "Sent.", None),
        ("draft", MAIL.replace("\n\n", "\nBody: "), "send it", "Sent.", None),
        ("draft", "Ready: " + MAIL.replace("\n\n", ", Body: ").replace("\n", ", "), "send it", "Sent.", None),
        ("waiting", "Here is the draft.\n\n" + MAIL, "", "", None),
        ("draft", "Drafted the email to Dray Gardens asking them to cut the hedge.", "send it", "Sent.", "email"),
        ("waiting", "I have an email to Dray Gardens ready for you.", "", "", "email"),
        ("draft", "To: Dray Gardens\nSubject: Hedge\n\nDrafted.", "send it", "Sent.", "email"),
        ("draft", MAIL.replace("Subject: Hedge\n", ""), "send it", "Sent.", "email"),
        ("draft", MAIL, "", "", "reply"),
        ("waiting", MAIL, "send it", "Sent.", "reply"),
        ("question", "Monday or Tuesday?", "Monday", "Booked for Monday.", None),
        ("question", "Monday or Tuesday?", "", "", "reply"),
        ("done", "The hedge is cut.", "", "", None),
        ("done", " ", "", "", "no report"),
    ],
)
def test_a_draft_has_the_email_in_it(beat, report, reply, second, problem):
    found = make.unfinished({"report": report, "reply": reply, "second_report": second}, beat)
    assert found is None if problem is None else problem in found


def test_a_draft_without_an_email_is_written_again(tmp_path):
    asked = []

    def paid(path, tasks, work, model):
        rows = {}
        for task in tasks:
            items = task["input"]["items"]
            if path.stem == "live":
                asked.append({i["id"]: i["kind"] for i in items})
            rows[task["key"]] = {"items": [{"id": i["id"], "text": f"{i['contact']} {i['id']} x"} for i in items]}
            for item, facts in zip(rows[task["key"]]["items"], items):
                two = facts.get("kind") in ("draft", "question")
                short = facts.get("kind") in ("draft", "waiting") and task["key"].split("/")[1] == "1"
                email = facts.get("kind") in ("draft", "waiting") and not short
                item |= {"report": MAIL if email else "Drafted it.", "reply": "ok" * two, "second_report": "ok" * two}
        return rows

    builder = make.Builder(["ellen"], paid, tmp_path, tmp_path / "out")
    builder.write()
    again = {i: kind for batch in asked[4:] for i, kind in batch.items()}
    assert again and set(again.values()) == {"draft", "waiting"}  # only those, and nothing that was already fine
    late = [t for t in builder.plans["ellen"]["topics"] if "beat" in t]
    assert len(late) == plan.LIVE and all(t["id"] in builder.text["ellen"] for t in late)
    assert all(make.EMAIL.search(builder.text["ellen"][i]["report"]) for i in again)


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


def test_the_small_d_asks_about_summarized_tasks_of_a_finished_person(made, monkeypatch, tmp_path, capsys):
    """It needs only the two published files, buys nothing about the chat again, and can't be moved to another one."""
    home, _ = made
    for name in ("people", "history"):  # without the build folder, as in a fresh checkout
        shutil.copytree(home / name, tmp_path / name)
    monkeypatch.setattr(short, "SOURCE", tmp_path)
    monkeypatch.setattr(cli, "HERE", tmp_path)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*.json*")}
    common = ["--experiment", "D", "--chat", "short", "--people", "ellen", "--rehearse"]
    cli.main(["make", *common, "--cap", "100", "--at-once", "6"])
    assert {path: path.read_bytes() for path in before} == before
    folder = tmp_path / "rehearsal" / "chronology" / "short"
    assert not any((folder / "build" / f"{step}.jsonl").exists() for step in ("first", "live", "names", "chats"))
    person, old = chronicle.cohort(["ellen"], folder, True, "short")["ellen"], curve.load(home / "people")["ellen"]
    assert (person["conversation"], person["workers"]) == (old["conversation"], old["workers"])
    recent = short._recent(old)
    late = {t["id"] for t in plan.plan("ellen")["topics"] if "beat" in t}
    assert len(person["questions"]) == 15 == len({q["topic"] for q in person["questions"]} & late)
    for q in person["questions"]:
        (owner,), number = q["right"], q["topic"][1:]
        assert owner.endswith(number) and not panels.mentions(recent, owner)
        reply = q["status"] in ("draft", "question")
        assert q["episode"].count("<user_message") == q["episode"].count("[SUCCESS]") == 1 + reply
        assert {at for at, _ in old["requests"][owner]} == {
            at.replace(" ", "T") for at in re.findall(r'<user_message timestamp="(.{16})', q["episode"])
        }
    assert {tuple(view["histories"]) for view in person["views"].values()} == {short.ARMS}

    tasks = chronicle.tasks({"ellen": person})
    assert len(tasks) == 15 * 4 * 2 * 3 and {len(t["input"]["names"]) for t in tasks} == {10, 1000}
    cli.main(["run", *common, "--cap", "100", "--at-once", "6", "--out", str(tmp_path / "out")])
    assert "Right worker        10   1,000" in capsys.readouterr().out
    assert not (tmp_path / "out" / "replay.csv").exists()

    (path,) = (folder / "people").glob("*.json")
    saved = json.loads(path.read_text())["person"]
    for change in (
        lambda p: p["questions"][0].update(right=p["questions"][1]["right"]),
        lambda p: p["questions"][0].update(topic=p["questions"][1]["topic"]),
        lambda p: p["questions"][0].update(episode=p["questions"][0]["episode"].replace("number", "nr")),
        lambda p: next(iter(p["views"].values())).update(summary=[1]),
        lambda p: p["questions"].pop(),
        lambda p: p.update(protocol={}),
    ):
        changed = json.loads(json.dumps(saved))
        change(changed)
        with pytest.raises(ValueError):
            short.load(changed, "ellen", True)

    # The chat, workers and date are read from the A–C person, so a change there must be refused as well.
    real = short.source
    other = next(w for w in old["workers"] if all(w not in q["right"] for q in saved["questions"]))
    for change in (
        lambda p: p["workers"].__setitem__(p["workers"].index(other), "Somebody Else"),
        lambda p: p["workers"].reverse(),
        lambda p: p.update(today="2028" + p["today"][4:]),
        lambda p: p["tasks"][0].update(workers=["Somebody Else"]),
        lambda p: p.update(conversation=p["conversation"] + " "),
    ):
        moved = real("ellen")
        change(moved)
        monkeypatch.setattr(short, "source", lambda who, moved=moved: moved)
        with pytest.raises(ValueError, match="has changed"):
            short.load(saved, "ellen", True)
    monkeypatch.setattr(short, "source", real)
    short.load(saved, "ellen", True)
    (tmp_path / "history" / "ellen.jsonl").unlink()
    with pytest.raises(ValueError, match="Missing ellen.jsonl"):
        short.load(saved, "ellen", True)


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


@pytest.mark.parametrize("error", ["duplicate", "omitted", "unknown", "cross-batch"])
def test_rejects_invalid_checker_batches_before_accepting_votes(tmp_path, monkeypatch, error):
    def malformed(path, tasks, work, model):
        rows = {}
        for task in tasks:
            asked = task["input"]["items"]
            assert all(re.fullmatch(r"q\d{1,2}", q["id"]) and set(q) == {"id", "text"} for q in asked)
            rows[task["key"]] = {"items": [dict(id=q["id"], answer="new", earlier="") for q in asked]}
        first = rows[tasks[0]["key"]]["items"]
        if model == SONNET:
            if error == "duplicate":
                first.append(first[0])
            elif error == "omitted":
                first.pop()
            elif error == "unknown":
                first[0]["id"] = "other"
            else:
                second = rows[tasks[1]["key"]]["items"]
                first[0], second[0] = second[0], first[0]
        return rows

    builder = make.Builder([], malformed, tmp_path, tmp_path / "out")
    asks = [{"id": f"ellen-{n:02}"} for n in range(11)]
    builder.plans = {"ellen": {"topics": [{"id": "t1", "at": "2026-01-01T12:00"}], "asks": asks}}
    monkeypatch.setattr(make, "ROUNDS", 1)
    builder.text = {"ellen": {q["id"]: {"text": f"Request {i}"} for i, q in enumerate(asks)}}
    with pytest.raises(ValueError, match="exactly one checker"):
        builder.check(1, {"ellen": asks})


def test_resolves_every_eligible_topic_to_distinct_workers_and_earlier_requests(tmp_path):
    builder = make.Builder([], None, tmp_path, tmp_path / "out")
    topics = [{"id": str(n), "at": f"2026-01-01T12:{n:02}"} for n in range(10)]
    question = dict(id="q", set=1, topic="0", kind="return", hint="thing", similar=[t["id"] for t in topics[1:]])
    builder.plans = {"ellen": {"topics": topics, "asks": [question]}}
    builder.asked = {"ellen": [question]}
    builder.text = {"ellen": {t["id"]: {"text": f"Initial {t['id']}"} for t in topics}}
    builder.text["ellen"]["q"] = {"text": "This future question must never appear in a worker log."}
    builder.checked = {"q": {model: dict(answer="same", earlier="0", id="opaque") for model in (SONNET, OTHER)}}
    builder.named = {
        f"ellen/{n}": {"gave_to": [name]}
        for n, name in enumerate(["Owner", "Missing", "Shared", "Shared", "A", "B", "C", "D", "E", "F"])
    }
    del builder.named["ellen/1"]
    builder.named["ellen/9"]["gave_to"].append(" ")  # a blank name is nobody
    builder.named["ellen/0"]["instructions"] = ["Original instructions"]
    builder.chats = {
        "ellen": {
            "gave": [
                dict(topic="0", names=["Owner"], instructions=["Revised instructions"], at="2026-01-01T12:10"),
            ],
            "conversation": "",
        }
    }
    data = builder._select("ellen", builder.plans["ellen"])
    assert data["questions"][0]["similar"] == ["Shared", "A", "B", "C", "D", "E", "F"]
    assert data["requests"]["Owner"] == [
        ["2026-01-01T12:00", "Original instructions"],
        ["2026-01-01T12:10", "Revised instructions"],
    ]
    assert data["requests"]["Shared"] == [["2026-01-01T12:02", "Initial 2"], ["2026-01-01T12:03", "Initial 3"]]
    assert data["selection"]["failed_naming_calls"] == 1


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


def test_every_draft_has_an_address_that_belongs_to_nobody():
    draft = "To: Harlow & Café Ltd\nSubject: roof\n\nHello, could you mend the roof? To: nobody else\n"
    assert make.addressed(draft) == draft.replace("Ltd", "Ltd (hello@harlowcafeltd.example)")
    assert make.addressed(make.addressed(draft)) == make.addressed(draft)
    for other in ("They can come on Monday or Friday. Which one?", "To: Mia (mia@home.example)\nSubject: hi\n\nHi"):
        assert make.addressed(other) == other


def test_follow_ups_still_in_the_chat_come_first(tmp_path, monkeypatch):
    """The checkers pass both, but part of the first task is only in the summary by now."""
    monkeypatch.setattr(make, "NEED", {"return": 0, "new": 0, "follow-up": 1})
    builder = make.Builder([], None, tmp_path, tmp_path / "out")
    at = ["2026-01-01T09:00", "2026-01-01T12:00"]
    topics = [{"id": str(n), "at": at[n], "beat": "draft"} for n in range(2)]
    builder.asked["ellen"] = [
        dict(id=f"q{n}", set=1, topic=str(n), kind="follow-up", hint="thing", similar=[]) for n in range(2)
    ]
    builder.text["ellen"] = {i: {"text": f"Text {i}"} for i in ("0", "1", "q0", "q1")}
    for n in range(2):
        builder.checked[f"q{n}"] = {m: dict(answer="same", earlier=str(n), id="x") for m in (SONNET, OTHER)}
    chat = (
        "<conversation_summary>Text 0 came up.</conversation_summary>\n"
        '<agent_message timestamp="2026-01-01 09:02:00">[SUCCESS] A: Sent.</agent_message>\n'
        '<user_message timestamp="2026-01-01 12:00:00">Text 1</user_message>\n'
        '<agent_message timestamp="2026-01-01 12:02:00">[SUCCESS] B: Sent.</agent_message>'
    )
    gave = [dict(topic=str(n), names=["AB"[n]], instructions=["Do it"], at=at[n]) for n in range(2)]
    builder.named, builder.chats = {}, {"ellen": {"gave": gave, "conversation": chat}}
    builder.plans["ellen"] = {"topics": topics, "asks": builder.asked["ellen"]}
    data = builder._select("ellen", builder.plans["ellen"])
    assert [q["right"] for q in data["questions"]] == [["B"]]
    assert [q["result"] for q in builder.asked["ellen"]] == ["spare", "kept"]


def _builder(tmp_path, people):
    """People with this many workers each and no questions, without any model."""
    builder = make.Builder([], None, tmp_path, tmp_path / "out")
    builder.named = {}
    builder.chats = {who: {"gave": [], "conversation": ""} for who in people}
    for who, workers in people.items():
        topics = [{"id": str(n), "at": "2026-01-01T12:00"} for n in range(workers)]
        builder.plans[who] = {"topics": topics, "asks": []}
        builder.asked[who] = []
        builder.text[who] = {t["id"]: {"text": "Old request"} for t in topics}
        builder.named |= {f"{who}/{n}": {"gave_to": [f"Worker {n}"]} for n in range(workers)}
        builder.filler[who] = dict.fromkeys(padding.FILLERS, {})
    return builder


def test_somebody_who_is_short_does_not_hold_up_the_others(tmp_path, monkeypatch):
    monkeypatch.setattr(make, "NEED", {"return": 0, "new": 0, "follow-up": 0})
    builder = _builder(tmp_path, {"ellen": 1000, "dwayne": 999, "fiona": 1000, "arjun": 1000})
    del builder.filler["arjun"]["prose"]
    said = (
        r"2 of 4 people are finished and saved. Still short: dwayne \(1 workers\); arjun \(the length of the filler\)"
    )
    with pytest.raises(SystemExit, match=said):
        builder.freeze()
    assert {p.stem for p in builder.ready.glob("*.json")} == {"ellen", "fiona"}
    assert json.loads((tmp_path / "selection-dwayne.json").read_text())["listed_workers"] == 999
    monkeypatch.setattr(make, "NEED", {"return": 1, "new": 0, "follow-up": 0})
    with pytest.raises(SystemExit, match=r"0 of 1 .* ellen \(1 return\)"):
        _builder(tmp_path / "b", {"ellen": 1000}).freeze()


def _picky(body):
    """Checkers that reject a third of the questions, which used to leave most people one or two short."""
    found = rehearse.answer(body)
    if "earlier" in str(body.get("output_config")):
        items = json.loads(found["content"][0]["text"])["items"]
        for item in items:
            if int(item["id"][1:]) % 3 == 0:
                item.update(answer="unclear", earlier="")
        found["content"][0]["text"] = json.dumps({"items": items})
    return found


def test_whoever_is_short_gets_more_questions_of_the_missing_kind(made, tmp_path, monkeypatch):
    home, _ = made
    monkeypatch.setattr(make, "NEED", {"return": 24, "new": 10, "follow-up": 5})
    for name in ("first", "live", "names", "chats", "later-1"):
        (tmp_path / f"{name}.jsonl").write_text((home / "build" / f"{name}.jsonl").read_text())
    paid = partial(jobs.run, ledger=tmp_path / "s.jsonl", cap=5, at_once=6, rehearse=_picky)
    make.build(["ellen"], paid, tmp_path, tmp_path / "people")
    person = curve.load(tmp_path / "people")["ellen"]
    assert Counter(q["kind"] for q in person["questions"]) == make.NEED
    audit = json.loads((tmp_path / "selection-ellen.json").read_text())
    more = [q for q in audit["questions"] if q["set"] > 1]
    first = [q for q in audit["questions"] if q["set"] == 1]
    assert len(first) == sum(plan.WRITE.values()) and more
    kept = Counter(q["kind"] for q in first if q["result"] == "kept")
    assert {q["kind"] for q in more} == {kind for kind, n in make.NEED.items() if kept[kind] < n}
    spent = Ledger.spent(tmp_path / "s.jsonl")
    make.build(["ellen"], paid, tmp_path, tmp_path / "people")
    assert Ledger.spent(tmp_path / "s.jsonl") == spent  # and nothing is bought twice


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
    (tmp_path / "people").mkdir()
    for who in ("ellen", "dwayne"):
        (tmp_path / "people" / f"{who}.json").write_text("from an older build")
    for name in ("first", "live", "names"):
        (tmp_path / f"{name}.jsonl").write_text((home / "build" / f"{name}.jsonl").read_text())
    paid = partial(jobs.run, ledger=tmp_path / "s.jsonl", cap=5, at_once=2, rehearse=_no_chats)
    with pytest.raises(SystemExit, match="1 of the chats failed"):
        make.build(["ellen"], paid, tmp_path, tmp_path / "people")
    assert [p.stem for p in (tmp_path / "people").iterdir()] == ["dwayne"]  # an old Ellen can't be used by mistake


def _broken(body):
    raise RuntimeError("no answer")


def test_it_gives_up_when_everything_fails(made, tmp_path):
    home, _ = made
    tasks = curve.tasks(curve.load(home / "people"), ["10"], 1, HAIKU)
    with pytest.raises(SystemExit, match="10 requests failed in a row"):
        jobs.run(tmp_path / "r.jsonl", tasks, poke.route, HAIKU, tmp_path / "s.jsonl", 5, 2, _broken)
    assert len(jobs.read(tmp_path / "r.jsonl")) < 16 and not jobs.answers(tmp_path / "r.jsonl", tasks)


def _limited(body):
    raise RuntimeError("over the limit (org: 1234abcd-12ab-34cd, model: x)")


def test_a_saved_error_does_not_name_the_account(made, tmp_path):
    home, _ = made
    tasks = curve.tasks(curve.load(home / "people"), ["10"], 1, HAIKU)[:1]
    jobs.run(tmp_path / "r.jsonl", tasks, poke.route, HAIKU, tmp_path / "s.jsonl", 5, 1, _limited)
    (row,) = jobs.read(tmp_path / "r.jsonl")
    assert "over the limit (org: (hidden), model: x)" in row["error"]


def test_an_answer_to_an_older_question_does_not_count(tmp_path):
    (tmp_path / "r.jsonl").write_text('{"key": "a", "print": "old"}\n{"key": "b", "print": "1", "error": "x"}\n')
    assert not jobs.answers(tmp_path / "r.jsonl", [{"key": "a", "print": "new"}, {"key": "b", "print": "1"}])
    assert jobs.answers(tmp_path / "r.jsonl", [{"key": "a", "print": "old"}])


def test_a_comment_or_a_price_does_not_throw_away_paid_answers(tmp_path):
    """The benchmark's own files are copied, edited and fingerprinted in a new process."""
    root = Path(jobs.__file__).parents[2]
    shutil.copytree(root / "evals", tmp_path / "evals", ignore=shutil.ignore_patterns("rehearsal", "__pycache__"))
    (tmp_path / "server").symlink_to(root / "server")

    def fingerprint(name=None, old="", new=""):
        path = tmp_path / "evals/overload" / (name or "jobs.py")
        before = path.read_text()
        assert old in before
        path.write_text(before.replace(old, new, 1) if old else before + new)
        script = "from evals.overload import jobs\nif __name__ == '__main__':\n    print(jobs.openpoke())\n"
        (tmp_path / "show.py").write_text(script)
        # -B, because Python can take two edits within a second for the same file and reuse what it compiled
        command = [sys.executable, "-B", "show.py"]
        shown = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=True)
        path.write_text(before)
        return shown.stdout.strip().splitlines()[-1]

    same = fingerprint()
    for name in ("poke.py", "models.py", "panels.py", "padding.py", "rehearse.py"):
        assert fingerprint(name, new="\n# a comment\n") == same
    assert fingerprint("models.py", "HAIKU: (0.10,", "HAIKU: (0.20,") == same
    assert fingerprint("models.py", "SUMMARY_TOKENS = 8_000,", "SUMMARY_TOKENS = 9_000,") != same  # sent
    assert fingerprint("poke.py", '"reply": result.response', '"reply": ""') != same  # recorded
    assert fingerprint("models.py", '"2023-06-01"', '"2024-01-01"') != same  # sent as well
    assert fingerprint("models.py", "api.anthropic.com", "other.invalid") != same
    # Stopping after the notification drops the next dispatch, even though the first request is identical.
    stop = "if self.workers.given and not summary.pending_handoffs:"
    assert fingerprint("poke.py", stop, "if self.workers.given or len(messages) > 1:") != same


def test_our_own_requests_count_only_while_they_stay_the_same(monkeypatch):
    given = {"model": SONNET, "system": "s", "items": [{"id": "1"}], "shape": "check"}

    def key():
        return make._task("k", given)["print"]

    same = key()
    monkeypatch.setitem(models.PRICES, SONNET, (9.0, 9.0, 9.0, 9.0))
    assert key() == same
    with monkeypatch.context() as patch:
        patch.setitem(make.SHAPES, "check", make.SHAPES["first"])
        assert key() != same
    with monkeypatch.context() as patch:
        patch.setattr(make, "question", partial(models.question, max_tokens=9_000))
        assert key() != same
    with monkeypatch.context() as patch:
        patch.setattr(models, "VERSION", {"anthropic-version": "2024-01-01"})
        assert key() != same
    assert key() == same


def test_other_filler_is_measured_again(tmp_path, monkeypatch):
    seen = []

    def paid(path, tasks, work, model):
        seen.append({t["key"]: t["print"] for t in tasks})
        return {}

    monkeypatch.setattr(make, "NEED", {"return": 0, "new": 0, "follow-up": 0})
    builder = _builder(tmp_path, {"ellen": 1000, "dwayne": 999})
    builder.paid = paid
    builder.measure()
    builder.measure()
    monkeypatch.setitem(padding.FILLERS, "prose", ["Something else entirely."])
    builder.measure()
    monkeypatch.setattr(padding, "CLOSE", 0.005)
    builder.measure()
    first, again, text, close = seen
    assert first == again and first.keys() == {"ellen/neutral", "ellen/prose"}  # nobody who isn't finished
    assert text["ellen/neutral"] == first["ellen/neutral"] and text["ellen/prose"] != first["ellen/prose"]
    assert not set(close.values()) & set(text.values())
