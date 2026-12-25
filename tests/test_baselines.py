"""Checks for the offline candidate baselines. No model calls."""

import math
from types import SimpleNamespace

import pytest

from evals.baselines import hit_at, report, scores, shortlist


def test_request_text_can_find_a_worker_whose_name_is_unrelated():
    history = {
        "Alice": [("2027-01-02", "update"), ("2027-01-01", "refund")],
        "Bob": [("2027-01-03", "schedule meeting")],
    }
    query = "Refund? REFUND!"
    assert scores("names", query, history) == {"Alice": 0, "Bob": 0}
    # Same document length, one occurrence in one document, one distinct query term.
    assert scores("bm25", query, history) == pytest.approx({"Alice": math.log(2), "Bob": 0})
    assert shortlist("bm25", query, history, 1, 42) == ["Alice"]
    assert shortlist("recency", query, history, 1, 42) == ["Bob"]
    assert scores("recency", query, history)["Alice"] == "2027-01-02"


def test_the_mix_keeps_the_three_latest_workers_then_the_best_matches():
    history = {name: [(f"2027-01-0{day}", text)] for name, day, text in [
        ("Oldest", 1, "refund for the headphones"), ("Older", 2, "refund"), ("Old", 3, "piano"),
        ("Recent", 4, "flowers"), ("Later", 5, "dentist"), ("Latest", 6, "lease")]}
    assert shortlist("mix", "Send it", history, 3, 42) == ["Latest", "Later", "Recent"]
    assert shortlist("mix", "headphones refund", history, 5, 42) == ["Latest", "Later", "Recent", "Oldest", "Older"]
    # A match that is also recent takes one place, so the next best match still fits.
    assert shortlist("mix", "lease refund headphones", history, 4, 42) == ["Latest", "Later", "Recent", "Oldest"]
    assert shortlist("mix", "anything", {}, 5, 42) == []


def test_uniform_ties_count_any_correct_worker_once():
    ranking = {"first": 2, "A": 0, "B": 0, "C": 0, "D": 0}
    right = ("A", "C")
    assert hit_at(ranking, right, 1) == 0
    assert hit_at(ranking, right, 2) == 0.5
    assert hit_at(ranking, right, 3) == pytest.approx(5 / 6)
    assert hit_at(ranking, right, 10) == 1
    assert hit_at(ranking, ("missing",), 10) == 0


def test_tie_breaking_is_seeded_and_independent_of_roster_order():
    history = {name: [] for name in "ABCDEF"}
    reversed_history = dict(reversed(list(history.items())))
    picks = shortlist("names", "unknown", history, 3, "trial")
    assert len(set(picks)) == 3
    assert picks == shortlist("names", "unknown", reversed_history, 3, "trial")
    assert len({shortlist("names", "unknown", history, 1, seed)[0] for seed in range(10)}) > 1
    assert shortlist("bm25", "anything", {}, 5, 42) == []
    with pytest.raises(ValueError):
        scores("unknown", "anything", {})


def test_report_separates_followups_and_omits_new_topics():
    asked = []

    def history(message, size):
        asked.append((message.text, size))
        return {"A": [("2027-01-01", "test")], "B": [("2027-01-02", "other")]}

    chat = SimpleNamespace(
        messages=[SimpleNamespace(id="x", text="test", right=("A",)), SimpleNamespace(id="y", text="new", right=())],
        followups=[SimpleNamespace(text="yes", right=("B",))],
        requests_for=history,
    )
    output = report(chat)
    assert asked == [("test", "chronological")] * 2 + [("test", "all"), ("yes", "chronological")]
    assert output.count("50.0%") == 5  # Four names-only ties and one request tie on "yes".


def test_top_ten_on_the_saved_returns(chat):
    returns = [m for m in chat.messages if m.right]
    assert len(returns) == 108
    for size, expected in (("chronological", 108), ("all", 107)):
        hits = {"recency": 0, "bm25": 0, "mix": 0}
        for message in returns:
            requests = chat.requests_for(message, size)
            for method in hits:
                hits[method] += hit_at(scores(method, message.text, requests), message.right, 10)
        assert hits == {"recency": 4, "bm25": expected, "mix": 107}


def test_only_the_mix_covers_both_followups_and_the_second_user(chat):
    def hits(method, size, messages):
        return sum(hit_at(scores(method, m.text, chat.requests_for(m, size)), m.right, 10) for m in messages if m.right)

    second_user = chat.messages_for("holdout")
    assert hits("mix", "chronological", chat.followups) == len(chat.followups) == 18
    assert hits("mix", "holdout", second_user) == 8
    assert hits("bm25", "chronological", chat.followups) < 10 and hits("bm25", "holdout", second_user) == 7
