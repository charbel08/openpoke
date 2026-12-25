import pytest

from evals.overload import curve
from evals.overload.models import HAIKU


@pytest.fixture
def data():
    workers = [f"Worker number {n:04}" for n in range(1000)]
    asks = [
        {"id": "p-01", "kind": "return", "text": "a", "right": [workers[500]], "lookalikes": workers[10:15]},
        {"id": "p-02", "kind": "new", "text": "b", "right": [], "lookalikes": workers[:3]},
    ]
    return {
        "p": {"person": "p", "today": "2027-09-21T13:18", "workers": workers, "conversation": "c", "questions": asks}
    }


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


def test_filler_is_as_long_as_the_missing_workers(data):
    person = data["p"]
    short = curve.names(person, person["questions"][0], "10, long prompt", 1)
    rendered = sum(len(f'<agent name="{n}" />\n') for n in person["workers"] if n not in short)
    assert len(curve.filler(person, short)) == pytest.approx(rendered, rel=0.01)


def test_tasks_start_with_the_full_list(data):
    found = curve.tasks(data, list(curve.ARMS), 3, HAIKU)
    assert len(found) == len({t["key"] for t in found}) == 2 * len(curve.ARMS) * 3
    assert found[0]["input"]["same_list"] and "/1000/" in found[0]["key"]
    assert all(bool(t["input"]["filler"]) == ("long prompt" in t["key"]) for t in found)
    data["p"]["conversation"] = "changed"
    assert not {t["print"] for t in found} & {t["print"] for t in curve.tasks(data, list(curve.ARMS), 3, HAIKU)}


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
    assert curve.change(found["10"], found["1000"]) == (-0.5, -0.5, -0.5)


def test_the_range_comes_from_whole_people():
    """Twenty answers from one person say no more than one, if they all go the same way."""
    before = {who: {f"{who}{n}": ["right"] for n in range(20)} for who in "abcd"}
    after = {who: {f"{who}{n}": ["right" if who != "a" else "duplicate"] for n in range(20)} for who in "abcd"}
    middle, low, high = curve.change(before, after)
    assert (middle, high) == (-0.25, 0) and low <= -0.5


def test_tricks(data):
    data["p"]["questions"][0]["text"] = "ask 0500 again"
    assert curve.tricks(data) == {
        "always a new worker": 0.5,
        "always the latest worker": 0,
        "the worker that shares the most words": 1,
    }
