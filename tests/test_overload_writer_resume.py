"""A fallback accepted by experiment D must survive restarting before replay or checking."""

import json
from collections import Counter

import pytest

from evals.overload import make


def _builder(folder, paid, *, pin_writes=True):
    builder = make.Builder([], paid, folder, folder / "people", pin_writes=pin_writes)
    topic = dict(id="t1", job="set an alarm", contact=None, thing="alarm", beat="done", at="2026-05-01T09:00")
    builder.plans = {"ellen": {"topics": [topic]}}
    builder.text = {"ellen": {}}
    return builder


def _questions(now="move the alarm"):
    return {"ellen": [dict(id="q1", topic="t1", hint="thing", similar=[], now=now)]}


def _answers(tasks, text):
    (task,) = tasks
    item = dict(id=task["input"]["items"][0]["id"], text=text)
    if task["input"]["shape"] == "live":
        item.update(report="Alarm set.", reply="", second_report="")
    return {task["key"]: {"items": [item]}}


@pytest.mark.parametrize("failures", [1, make.ROUNDS + 1])
def test_fallback_survives_resume_before_replay_and_later_checks(tmp_path, failures):
    calls = Counter()

    def flaky(path, tasks, work, model):
        calls[path.stem] += 1
        n = calls[path.stem]
        if path.stem == "live":
            if n <= failures:
                return {}
            assert ("Check each name" in tasks[0]["input"]["system"]) == (failures >= make.ROUNDS)
            return _answers(tasks, f"set alarm {n}")
        return {} if n == 1 else _answers(tasks, f"move alarm {n}")

    first = _builder(tmp_path, flaky)
    first.write(complete=True)
    stopped = _builder(tmp_path, flaky)
    stopped.write(complete=True)
    assert stopped.text == first.text
    stopped.later(1, _questions())
    resumed = _builder(tmp_path, flaky)
    resumed.write(complete=True)
    resumed.later(1, _questions())
    assert resumed.text == stopped.text
    assert calls == {"live": failures + 1, "later-1": 2}


def test_writer_changes_and_corrupt_or_partial_pins(tmp_path, monkeypatch):
    calls = []

    def writer(path, tasks, work, model):
        calls.append((path.stem, model))
        return _answers(tasks, f"set alarm {len(calls)}")

    def build(now):
        b = _builder(tmp_path, writer)
        b.write(complete=True)
        b.later(1, _questions(now))
        return b

    first = build("move the alarm")
    build("cancel the alarm")
    assert [s for s, _ in calls] == ["live", "later-1", "later-1"]
    with monkeypatch.context() as patch:
        patch.setattr(make, "SONNET", "different writer")
        changed = build("move the alarm")
        assert changed.text != first.text
        assert calls[-2:] == [("live", "different writer"), ("later-1", "different writer")]
    assert build("move the alarm").text == first.text
    assert len(calls) == 5
    for path in (tmp_path / "pins").glob("live-*.json"):
        saved = json.loads(path.read_text())
        saved["items"].pop("t1")
        path.write_text(json.dumps(saved))
    with pytest.raises(ValueError, match="Invalid frozen writer"):
        build("move the alarm")
    assert len(calls) == 5


def test_unfinished_script_is_retryable_and_unpinned_builds_ignore_pins(tmp_path):
    incomplete = _builder(tmp_path, lambda *args: {})
    incomplete.write(complete=True)
    assert incomplete.text["ellen"] == {}
    assert not list((tmp_path / "pins").glob("*.json"))
    for enabled in (True, False):
        writer = _builder(tmp_path, lambda path, tasks, *_: _answers(tasks, f"set alarm {enabled}"), pin_writes=enabled)
        writer.write(complete=True)
        assert writer.text["ellen"]["t1"]["text"] == f"set alarm {enabled}"


def test_checker_appends_literal_extra_instructions_for_both_judges(tmp_path):
    prompts = []

    def checker(path, tasks, work, model):
        (task,) = tasks
        prompts.append(task["input"]["system"])
        return {task["key"]: {"items": [dict(id="q1", answer="same", earlier="t1")]}}

    b = _builder(tmp_path, checker)
    b.text["ellen"]["q1"] = {"text": "move my alarm"}
    b.check(1, _questions())
    extra = "\nReject answers available directly in {history}."
    b.check(1, _questions(), extra_instructions=extra)
    assert prompts[2:] == [p + extra for p in prompts[:2]]


def test_even_cached_invalid_scripts_leave_a_fresh_retry_for_missing_items(tmp_path):
    cache, bought = {}, []

    def writer(path, tasks, work, model):
        (job,) = tasks
        key = job["key"], job["print"]
        if key not in cache:
            ids = [item["id"] for item in job["input"]["items"]]
            bought.append(ids)
            items = [
                dict(
                    id=i,
                    text=f"alarm {i}",
                    reply="",
                    second_report="",
                    report="Done" if i == "t1" or len(bought) > 6 else "",
                )
                for i in ids
            ]
            cache[key] = dict(items=items)
        return {job["key"]: cache[key]}

    def build():
        b = _builder(tmp_path, writer)
        topics = b.plans["ellen"]["topics"]
        topics.append({**topics[0], "id": "t2"})
        b.write(complete=True)
        return b.text["ellen"]

    assert set(build()) == {"t1"}
    assert len(bought) == 6
    assert set(build()) == {"t1", "t2"}
    assert bought[6:] == [["t2"]]
    assert set(build()) == {"t1", "t2"} and len(bought) == 7
