"""Matched interventions on a single frozen registry."""

from html import escape

import pytest

from evals.overload import models, padding, panels
from evals.overload.models import HAIKU
from evals.overload.padding import FILLERS, render, words


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setattr(models, "count", lambda model, text: len(text) // 4)
    workers = [f"Job {i:04}" for i in range(1000)]
    owner = workers[500] = 'Lee & "Co"'
    history = f"Earlier {escape(owner)}. [SUCCESS] {escape(escape(owner))}: Done. {owner} replied."
    person = {"today": "2027-09-21T13:18", "workers": workers, "conversation": history}
    q = {
        "id": "user-42",
        "kind": "follow-up",
        "text": "ok send that",
        "right": [owner],
        "similar": workers[10:110],
    }
    pages = panels.pages({**person, "questions": [q]})
    person["filler"] = {f: padding.measure(workers, pages, f, HAIKU) for f in FILLERS}
    return person, q


def test_registry_and_query_constant_across_all_arms(case):
    person, q = case
    for arm in panels.A + panels.B + panels.C:
        shown = panels.panel(person, q, arm, 2)
        assert shown["registry"] is person["workers"]
        assert len(set(shown["names"])) == len(shown["names"]) == int(arm.partition(",")[0])
        assert shown["text"] == q["text"] and shown["moment"] == person["today"]
        assert shown["same_list"] == (arm == "1000")
        assert shown == panels.panel(person, q, arm, 2)


def test_nested_sweep_preserves_chronology_and_owner(case):
    person, q = case
    for attempt in (1, 2, 3):
        previous = []
        for size in panels.SIZES:
            listed = panels.panel(person, q, str(size), attempt)["names"]
            assert len(listed) == size and q["right"][0] in listed
            keep = set(previous)
            assert [name for name in listed if name in keep] == previous
            previous = listed
        assert previous == person["workers"]


def test_controls_retain_the_same_ten_in_full_order(case):
    person, q = case
    short = panels.panel(person, q, "10", 1)
    full = render(person["workers"])
    first, second = [panels.panel(person, q, arm, 1) for arm in panels.B]
    assert first["body"] != second["body"]
    for shown, arm in ((first, panels.B[0]), (second, panels.B[1])):
        assert shown["names"] == short["names"]
        assert len(shown["body"]) == pytest.approx(len(full), rel=0.011)  # the count here is by letters
        lines = shown["body"].splitlines()
        assert [n for n, (a, b) in enumerate(zip(full.splitlines(), lines, strict=True)) if a == b] == [
            person["workers"].index(name) for name in short["names"]
        ]
        replaced = words(full) - words(render(short["names"]))
        ratio = person["filler"][panels.FILLER[arm]]["pages"][f"{q['id']}/1"]["ratio"]
        assert sum(len(s.split()) for s in lines if "<" not in s) == pytest.approx(ratio * replaced, abs=1)


def test_a_page_with_the_wrong_length_is_left_out(case):
    person, q = case
    neutral, prose = panels.B
    pages = person["filler"]["neutral"]["pages"]
    pages[f"{q['id']}/2"]["tokens"] *= 1.02
    assert panels.panel(person, q, neutral, 1) is None  # every attempt goes, so the pairs stay complete
    assert panels.exclusion(person, q, neutral) == "filler not as long as the full list"
    assert panels.panel(person, q, prose, 1) and panels.panel(person, q, "1000", 1)
    del person["filler"]["prose"]["pages"][f"{q['id']}/3"]
    assert panels.exclusion(person, q, prose) == "filler not as long as the full list"


def test_other_filler_than_was_measured_is_refused(case, monkeypatch):
    person, q = case
    monkeypatch.setitem(FILLERS, "prose", ["Something else entirely."])
    with pytest.raises(ValueError, match="Run make again"):
        panels.panel(person, q, panels.B[1], 1)


def test_history_and_display_cross_independently(case):
    person, q = case
    both, history, display, neither = [panels.panel(person, q, arm, 3) for arm in panels.C]
    assert both == panels.panel(person, q, "10", 3)
    assert both["conversation"] == history["conversation"] == person["conversation"]
    assert (
        display["conversation"]
        == neither["conversation"]
        == "Earlier [worker]. [SUCCESS] [worker]: Done. [worker] replied."
    )
    assert both["names"] == display["names"] and history["names"] == neither["names"]
    changed = [(a, b) for a, b in zip(both["names"], history["names"], strict=True) if a != b]
    assert len(changed) == 1 and changed[0][0] == q["right"][0]
    assert changed[0][1] not in q["similar"]


def test_absent_owner_and_non_followups_exclude_all_four_cells(case):
    person, q = case
    for arm in panels.C:
        assert panels.panel(person, {**q, "kind": "return"}, arm, 1) is None
        assert panels.panel({**person, "conversation": "Some other worker"}, q, arm, 1) is None
        named = {**q, "text": f"ask {escape(q['right'][0])} again"}
        assert panels.panel(person, named, arm, 1) is None


def test_never_call_a_short_registry_one_thousand(case):
    person, q = case
    person["workers"].pop()
    assert panels.panel(person, q, "1000", 1) is None
    assert panels.exclusion(person, q, "1000")
