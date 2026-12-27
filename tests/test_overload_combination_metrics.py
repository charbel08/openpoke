import csv

import pytest

from evals.overload import combinations


DATA = {
    "p": dict(
        workers=["Ada", "Bob"],
        conversation="",
        questions=[
            dict(id="old", kind="return", right=["Ada"]),
            dict(id="new", kind="new", right=[]),
            dict(id="follow", kind="follow-up", right=["Bob"]),
            dict(id="draft", kind="draft", right=["Bob"]),
        ],
    )
}


def _answer(names, *shown, cost=0.001):
    checks = [dict(name="Proposed", shown=[name]) for name in shown]
    return dict(gave_to=names, used=dict(cost=cost, calls=1 + bool(checks)), checked=checks)


def _read(path):
    with path.open() as stream:
        return list(csv.DictReader(stream))


def test_routing_cost_pools_attempts_and_counts_all_of_a(tmp_path):
    rows = {
        "old/1000/1": _answer(["Ada"]),
        "new/1000/1": _answer(["Fresh"]),
        "follow/1000/1": dict(_answer([]), stop_reason="refusal"),
        "draft/1000, same message/1": _answer(["Bob"], cost=0.003001),
        "new/1000, names+check/1": _answer(["Bob"], "Bob", cost=0.002),
        "old/10/1": _answer(["Fresh"], cost=1),
    }
    combinations.report(DATA, rows, tmp_path)
    costs = {(r["list"], r["scope"]): r for r in _read(tmp_path / "costs.csv")}
    for scope, n, right, usd in [("A", 3, 2, 0.003), ("C", 1, 1, 0.003001), ("A+C", 4, 3, 0.006001)]:
        row = costs["Every name", scope]
        assert (int(row["trials"]), int(row["right"])) == (n, right)
        assert float(row["usd"]) == usd
        assert float(row["usd_per_1000"]) == pytest.approx(1000 * usd / n)
    assert float(costs["names+check", "A"]["usd_per_1000"]) == 2  # two calls for one message
    assert ("names+check", "A+C") not in costs


def test_check_pairs_use_question_and_attempt_even_if_results_arrive_out_of_order(tmp_path):
    rows = {
        "old/1000, BM25+cards/1": _answer(["Fresh"]),
        "old/1000, BM25+cards/2": _answer(["Ada"]),
        "old/1000, BM25+check+cards/2": _answer(["Fresh"], "Bob"),
        "old/1000, BM25+check+cards/1": _answer(["Ada", "Bob"], "Bob", "Ada"),
        "draft/1000, same message, BM25+cards/1": _answer(["Fresh"]),
        "draft/1000, same message, BM25+cards/2": _answer(["Bob"]),
        "draft/1000, same message, BM25+check+cards/2": _answer(["Bob"], "Bob"),
        "draft/1000, same message, BM25+check+cards/1": _answer(["Bob"]),
    }
    combinations.report(DATA, rows, tmp_path)
    checks = {(r["kind"], r["suggestions"]): r for r in _read(tmp_path / "checks.csv")}
    old = checks["return", "True"]
    assert old["pairs"] == "2" and old["owner_shown"] == "1"
    assert old["right_without_check"] == old["duplicates_with_check"] == "1"
    assert old["owner_chosen_alone_when_shown"] == old["right_with_check"] == "0"
    assert old["duplicates_without_check"] == "1" and old["duplicate_to_right"] == "0"
    shown, unshown = checks["draft", "True"], checks["draft", "False"]
    assert shown["pairs"] == unshown["pairs"] == "1"
    assert shown["duplicates_without_check"] == shown["duplicate_to_right"] == "0"
    assert unshown["duplicates_without_check"] == unshown["duplicate_to_right"] == "1"
    assert shown["owner_shown"] == shown["owner_chosen_alone_when_shown"] == "1"
    assert unshown["owner_shown"] == unshown["owner_chosen_alone_when_shown"] == "0"


def test_check_cannot_pair_different_attempts(tmp_path):
    rows = {
        "old/1000, BM25+cards/1": _answer(["Fresh"]),
        "old/1000, BM25+check+cards/2": _answer(["Ada"], "Ada"),
    }
    with pytest.raises(ValueError, match="Missing paired check answer"):
        combinations.report(DATA, rows, tmp_path)
