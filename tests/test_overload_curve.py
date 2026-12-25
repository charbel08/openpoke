import pytest

from evals.overload import curve, jobs, models, padding, panels, poke
from evals.overload.models import HAIKU


@pytest.fixture
def data(monkeypatch):
    monkeypatch.setattr(models, "count", lambda model, text: len(text) // 4)
    workers = [f"Worker number {n:04}" for n in range(1000)]
    asks = [
        {"id": "p-01", "kind": "return", "text": "a", "right": [workers[500]], "lookalikes": workers[10:15]},
        {"id": "p-02", "kind": "new", "text": "b", "right": [], "lookalikes": workers[:5]},
    ]
    for ask in asks:
        ask["similar"] = ask["lookalikes"] + workers[20:28]
    person = {
        "person": "p",
        "today": "2027-09-21T13:18",
        "workers": workers,
        "conversation": "c",
        "questions": asks,
    }
    person["filler"] = {f: padding.measure(workers, panels.pages(person), f, HAIKU) for f in padding.FILLERS}
    return {"p": person}


@pytest.mark.parametrize("which", [0, 1])
def test_longer_lists_contain_the_shorter_ones(data, which):
    person, asked = data["p"], data["p"]["questions"][which]
    lists = [curve.names(person, asked, str(size), 1) for size in curve.SIZES]
    assert [len(n) for n in lists] == list(curve.SIZES)
    assert all(set(a) < set(b) for a, b in zip(lists, lists[1:]))
    assert all(set(asked["right"]) <= set(n) and n == sorted(n) for n in lists)  # oldest first
    assert lists[1] != curve.names(person, asked, "30", 2)


def test_lookalikes_are_all_in_or_all_out(data):
    person = data["p"]
    for asked in person["questions"]:
        without, with_them = (set(curve.names(person, asked, a, 1)) for a in ("100, no lookalikes", "100, lookalikes"))
        assert len(without) == len(with_them) == 100
        assert not without & set(asked["lookalikes"]) and set(asked["lookalikes"]) <= with_them


def test_tasks_start_with_the_full_list(data):
    found = curve.tasks(data, list(curve.ARMS), 3, HAIKU)
    assert len(found) == len({t["key"] for t in found}) == 2 * (len(curve.ARMS) - len(panels.D)) * 3
    assert found[0]["input"]["same_list"] and "/1000/" in found[0]["key"]
    assert all(("body" in t["input"]) == (t["key"].split("/")[1] in panels.C) for t in found)
    prints = {t["print"] for t in found}
    data["p"]["selection"] = {"note": "nothing the model sees"}
    assert prints == {t["print"] for t in curve.tasks(data, list(curve.ARMS), 3, HAIKU)}
    data["p"]["conversation"] = "changed"
    assert not prints & {t["print"] for t in curve.tasks(data, list(curve.ARMS), 3, HAIKU)}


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
def test_marks(right, gave_to, outcome):
    assert curve.mark(right, ["A", "B"], gave_to) == outcome


def test_scores_come_from_the_saved_answers(data):
    rows = {
        "p-01/10/1": {"gave_to": ["Worker number 0500"]},
        "p-02/10/1": {"gave_to": ["Something new"]},
        "p-01/1000/1": {"gave_to": ["Worker number 0010"]},
        "p-02/1000/1": {"gave_to": ["Something new"]},
    }
    found = curve.table(data, rows)
    assert curve.share(found["10"]) == 1 and curve.share(found["1000"]) == 0.5
    assert curve.share(found["1000"], "wrong worker") == 0.5
    assert curve.change(found["10"], found["1000"]) == (-0.5, None, None)


def _scripted_response(body):
    """A good short-list dispatch, a refusal, or an interrupted dispatch after a notification."""
    text = "".join(block["text"] for block in body["messages"][0]["content"])
    usage = dict(input_tokens=100, output_tokens=5)
    if text.count("<agent name=") == 10:
        name = "Worker number 0500" if "<new_user_message>\na\n" in text else "Fresh"
        call = dict(
            type="tool_use", id="1", name="send_message_to_agent", input=dict(agent_name=name, instructions="go")
        )
        return dict(stop_reason="tool_use", content=[call], usage=usage)
    if "<new_user_message>\na\n" in text:
        return dict(stop_reason="refusal", content=[], usage=usage)
    if len(body["messages"]) == 1:
        call = dict(type="tool_use", id="1", name="send_message_to_user", input=dict(message="On it."))
        return dict(stop_reason="tool_use", content=[call], usage=usage)
    partial = dict(type="tool_use", id="2", name="send_message_to_agent", input=dict(agent_name="Fresh"))
    return dict(stop_reason="max_tokens", content=[partial], usage=usage)


def _unexpected_retry(body):
    raise AssertionError("A completed model response was retried")


def test_model_stops_survive_resume_and_count_in_paired_scores(data, tmp_path):
    tasks = curve.tasks(data, ["10", "1000"], 1, HAIKU)
    log, ledger = tmp_path / "trials.jsonl", tmp_path / "ledger.jsonl"
    args = (log, tasks, poke.route, HAIKU, ledger, 1, 1)
    rows = jobs.run(*args, rehearse=_scripted_response)
    for question, reason, calls in [("p-01", "refusal", 1), ("p-02", "max_tokens", 2)]:
        row = rows[f"{question}/1000/1"]
        assert row["stop_reason"] == reason and row["gave_to"] == []
        assert row["used"]["calls"] == calls and row["used"]["cost"] > 0
    before = ledger.read_bytes()
    assert jobs.run(*args, rehearse=_unexpected_retry) == rows
    assert len(jobs.read(log)) == 4 and ledger.read_bytes() == before

    results, effects = curve.report(curve.table(data, jobs.answers(log, tasks)), data, tmp_path, "test")
    long = {r["kind"]: r for r in results if r["arm"] == "1000"}
    assert long["return"]["refusal"] == long["new"]["max_tokens"] == 1
    assert all(r["accuracy"] == r["no_worker"] == 0 and r["trials"] == 1 for r in long.values())
    assert len(effects) == 2 and all(e["change"] == -1 and e["pairs"] == 1 for e in effects)


def test_the_range_comes_from_whole_people():
    """Twenty answers from one person say no more than one, if they all go the same way."""
    before = {who: {(f"{who}{n}", 1): "right" for n in range(20)} for who in "abcd"}
    after = {who: {(f"{who}{n}", 1): "right" if who != "a" else "duplicate" for n in range(20)} for who in "abcd"}
    middle, low, high = curve.change(before, after)
    assert (middle, high) == (-0.25, 0) and low <= -0.5


def test_tricks(data):
    data["p"]["questions"][0]["text"] = "ask 0500 again"
    assert curve.tricks(data) == {
        "always a new worker": 0.5,
        "always the latest worker": 0,
        "the worker that shares the most words": 1,
    }


def test_same_answer_same_grade_even_if_an_existing_worker_is_hidden(data):
    worker = data["p"]["workers"][-1]
    rows = {f"{q['id']}/{arm}/1": {"gave_to": [worker]} for q in data["p"]["questions"] for arm in panels.A}
    assert worker not in curve.names(data["p"], data["p"]["questions"][1], "10", 1)
    graded = curve.table(data, rows)
    assert all(arm == graded["1000"] for arm in graded.values())
    assert set(graded["10"]["p"].values()) == {"wrong worker"}


def test_attempts_are_paired_by_id(data):
    rows = {"p-01/10/1": {"gave_to": ["Worker number 0500"]}, "p-01/1000/2": {"gave_to": []}}
    found = curve.table(data, rows)
    with pytest.raises(ValueError, match="attempt"):
        curve.change(found["10"], found["1000"])


def test_effects_are_separate_and_history_is_a_four_cell_contrast(tmp_path, data):
    q = dict(data["p"]["questions"][0], id="p-03", kind="follow-up")
    data["p"]["questions"].append(q)
    rows = {f"p-03/{arm}/1": {"gave_to": [] if arm == panels.D[3] else q["right"]} for arm in panels.D}
    for arm in ("10", "1000"):
        rows[f"p-01/{arm}/1"] = {"gave_to": [] if arm == "1000" else q["right"]}
        rows[f"p-02/{arm}/1"] = {"gave_to": ["Fresh"] if arm == "1000" else []}
    _, effects = curve.report(curve.table(data, rows), data, tmp_path, "test")
    (primary,) = [r for r in effects if r["primary"]]
    assert (primary["kind"], primary["change"], primary["pairs"]) == ("return", -1, 1)
    assert [r["change"] for r in effects if r["experiment"] == "D"] == [0, 1, 1]
    assert [r["change"] for r in effects if r["kind"] == "new"] == [1]
