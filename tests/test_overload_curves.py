"""No provider calls. Each message is an independent case, each try a repeated draw."""

import json

import pytest

from evals.overload.curves import contrasts, summarize


def trial(message, size, hit, attempt=1, **overrides):
    return {"method": "bm25", "condition": "reference", "kind": "return", "message": message,
            "try": attempt, "size": size, "hit": hit, **overrides}


def test_capacity_is_relative_inclusive_and_stops_before_the_first_dip():
    rows = [trial("a", size, hit) for size, hit in [(10, .8), (20, .72), (30, .71), (40, .9)]]
    points = summarize(rows, [40, 20, 10, 30], "hit")
    assert [p["size"] for p in points] == [10, 20, 30, 40]
    assert [p["drop"] for p in points] == pytest.approx([0, .08, .09, -.1])
    assert all(p["capacity"] == 20 and not p["capacity_censored"] for p in points)
    assert all(p["low"] is None and p["high"] is None for p in points)  # one case
    assert json.loads(json.dumps(points, allow_nan=False)) == points


def test_zero_reference_and_distinct_methods_conditions_are_never_pooled():
    rows = [trial("a", size, hit, **config) for size in [10, 20]
            for config, hit in [({}, 0), ({"condition": "high"}, .7), ({"method": "all"}, 1),
                                ({"kind": "new"}, None)]]
    points = summarize(rows, [10, 20], "hit")
    assert len(points) == 6
    assert {p["kind"] for p in points} == {"return"}
    for point in points:
        if point["score"] == 0:
            assert point["capacity"] is None and point["capacity_censored"] is None
        else:
            assert point["capacity"] == 20 and point["capacity_censored"]


def test_bootstrap_resamples_cases_and_weights_them_equally():
    # Case a loses a point on each of ten tries, b gains a point on its only try.
    rows = [trial("a", size, int(size == 10), t) for size in [10, 20] for t in range(1, 11)]
    rows += [trial("b", 10, 0), trial("b", 20, 1)]
    baseline, point = summarize(rows, [10, 20], "hit")
    assert point["score"] == baseline["score"] == .5
    assert point["pairs"] == 11 and point["paired_cases"] == 2
    assert (point["drop"], point["low"], point["high"]) == (0, -1, 1)
    assert summarize(rows[::-1], [10, 20], "hit") == [baseline, point]


def test_incomplete_points_pair_by_attempt_and_suppress_capacity():
    rows = [trial("a", 10, 1), trial("a", 10, 0, 2), trial("b", 10, 0),
            trial("a", 20, 1), trial("a", 20, None, 2, error="failed"), trial("b", 20, 1)]
    start, middle, missing = summarize(rows, [10, 20, 30], "hit")
    assert start["complete"] and start["score"] == .25
    assert not middle["complete"] and middle["errors"] == 1
    assert middle["pairs"] == 2 and middle["drop"] == -.5
    assert missing["expected"] == 3 and missing["trials"] == 0
    assert missing["score"] is None and missing["drop"] is None
    assert all(not p["panel_complete"] and p["capacity"] is None for p in [start, middle, missing])


def test_live_breakdown_and_conditional_accuracy_use_observed_visibility():
    rows = [trial(str(i), 10, int(i < 4), correct=int(i == 0), mark=mark, latency_ms=10*i,
                  prompt_tokens=200, cost=.01, roster_chars=300)
            for i, mark in enumerate(["right", "wrong", "duplicate", "right + extra", "no worker"])]
    rows += [trial("n", 10, None, kind="new", correct=1, mark="right")]
    grouped = {p["kind"]: p for p in summarize(rows, [10], "correct")}
    back, new = grouped["return"], grouped["new"]
    assert back["score"] == .2 and back["shown"] == 4 and back["correct_when_shown"] == .25
    assert all(back[key] == 1 for key in ["right", "duplicate", "wrong", "extra", "no_worker"])
    assert back["latency_ms"] == 20 and back["p95_latency_ms"] == 40 and back["cost"] == .01
    assert back["prompt_tokens"] == 200 and back["roster_chars"] == 300
    assert new["score"] == 1 and new["shown"] is None and new["latency_ms"] is None


def test_no_visible_owner_and_repeated_trial():
    row = trial("a", 10, 0, mark="duplicate", correct=0)
    assert summarize([row], [10], "correct")[0]["correct_when_shown"] is None
    with pytest.raises(ValueError, match="duplicate trial"):
        summarize([row, row], [10], "correct")


def test_contrasts_change_one_factor_at_fixed_size_and_kind():
    rows = [trial("a", size, hit, method=method, condition=condition)
            for size in (10, 100)
            for method, condition, hit in [("full", "reference", .9), ("full", "high", .5),
                                            ("padded", "high", .7), ("padded", "reference", .8)]]
    rows += [trial("n", 10, None, method="full", kind="new")]
    pairs = contrasts(rows, "hit")
    assert len(pairs) == 8 and all(p["complete"] and p["pairs"] == 1 for p in pairs)
    deltas = {(p["comparison"], p["method"], p["condition"]): p["drop"] for p in pairs if p["size"] == 10}
    assert deltas == pytest.approx({("condition", "full", "high"): .4, ("condition", "padded", "high"): .1,
                                    ("method", "padded", "reference"): .1, ("method", "padded", "high"): -.2})


def test_contrasts_score_only_matched_attempts_and_show_incomplete_pairs():
    rows = [trial("a", 10, 1, method="full"), trial("b", 10, 0, method="full"),
            trial("c", 10, 1, method="full"), trial("a", 10, 0, method="oracle-hard"),
            trial("b", 10, 1, method="oracle-hard"), trial("c", 10, None, method="oracle-hard", error="failed"),
            trial("a", 20, 0, method="oracle-hard")]
    partial, absent = contrasts(rows, "hit")
    assert not partial["complete"] and partial["expected"] == 3
    assert partial["pairs"] == partial["paired_cases"] == 2
    assert partial["reference_score"] == partial["score"] == .5
    assert (partial["drop"], partial["low"], partial["high"]) == (0, -1, 1)
    assert absent["pairs"] == 0 and absent["drop"] is None and not absent["complete"]
    assert contrasts(rows[::-1], "hit") == [partial, absent]
