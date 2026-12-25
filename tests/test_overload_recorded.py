"""Offline checks on made-up turns. No recorded message or model access is needed."""

import csv
import hashlib
from dataclasses import replace

import pytest

from evals.overload import history, ranking, recorded


def turn():
    names = {
        "Repairs": [("2027-01-01", "Boiler"), ("2027-02-02", "Valve")],
        "Travel": [("2027-01-02", "Train")],
        "Newest": [("2027-02-01", "Library")],
    }
    return history.Turn(
        "v1",
        "2027-03-02",
        "heating",
        "Boiler news?",
        '<user_message timestamp="2027-02-01">Hi</user_message>',
        ("Repairs",),
        names,
        _reserved=frozenset([hashlib.sha256(b"Future").digest()]),
    )


def test_expansion_preserves_every_original_worker_and_is_independent_of_answers():
    t = turn()
    pool = [("Repairs", "wrong history"), ("Future", "future"), ("Fresh 0", "again")]
    pool += [(f"Fresh {i}", f"Ask {i}") for i in range(997)]
    panels = dict(recorded.expanded(t, pool, 0))
    assert list(panels) == [250, 500, 1000]
    previous = t.requests
    for size, roster in panels.items():
        assert len(roster) == size and "Future" not in roster
        assert [(n, roster[n]) for n in roster if n in previous] == list(previous.items())
        assert list(roster)[-1] == "Newest"
        assert all(roster[n][0][0] < "2027-02-01" for n in roster.keys() - t.requests.keys())
        previous = roster
    assert dict(recorded.expanded(replace(t, query="Train?", right=("Travel",)), pool, 0)) == panels
    assert dict(recorded.expanded(t, pool, 1))[250] != panels[250]
    with pytest.raises(ValueError, match="Not enough"):
        list(recorded.expanded(t, pool[:10], 0))


def test_hybrid_preserves_the_saved_ten_and_every_latest_timestamp():
    t = turn()
    t.requests.update({f"Old {i}": [("2027-01-01", "First"), ("2027-02-15", "Next")] for i in range(10)})
    kept = t.shown["stress10", 1] = [n for n in t.requests if n not in ("Travel", "Old 1", "Old 7")]
    pool = [("Repairs", "collision"), ("Travel", "collision"), ("Future", "collision")]
    pool += [(f"Fresh {i}", f"Ask {i}") for i in (1, 2, 3, 3)]
    result = recorded.hybrid(t, 1, pool)
    assert len(kept) == 10 and set(result) == set(kept) | {"Fresh 1", "Fresh 2", "Fresh 3"}
    for old, new in zip(t.requests, result, strict=True):
        if old in kept:
            assert old == new and t.requests[old] == result[new]
        else:
            assert result[new] == [(max(at for at, _ in t.requests[old]), f"Ask {new[-1]}")]
    different = replace(t, query="Fresh 1", right=("Newest",))
    assert list(recorded.hybrid(different, 1, pool).items()) == list(result.items())


def test_bridge_pairs_attempts_and_resamples_whole_topics(monkeypatch):
    t = turn()
    for n in history.TRIES:
        t.shown["stress10", n] = ["Repairs"]
    # Two messages from one topic improve. The other topic regresses.
    turns = [t, replace(t, id="v2"), replace(t, id="v3", topic="train", query="Travel?")]

    def fake_profile(query, conversation, right, requests):
        hit = ("Travel" in requests) == (query == "Travel?")
        return dict.fromkeys(("bm25_at10", "bm25-context_at10", "mix_at10"), hit)

    monkeypatch.setattr(recorded, "profile", fake_profile)
    rows = recorded.bridge(turns, [("A", "task"), ("B", "another")])
    for row in rows:
        assert (row["cases"], row["topics"], row["matched_panels"]) == (3, 2, 9)
        assert (row["historical"], row["hybrid"], row["hybrid_minus_historical"]) == (1 / 3, 2 / 3, 1 / 3)
        assert (row["low"], row["high"]) == (-1, 1)


def test_rankers_use_only_their_declared_inputs_and_average_ties():
    requests = {f"Cafe {i}": [(f"2027-01-{i:02}", "cakes" if i == 1 else "coffee")] for i in range(1, 21)}
    right = ("Cafe 1",)
    actual = recorded.profile("cakes", "", right, requests)
    assert actual == {"recency_at10": 0, "names_at10": 0.5, "bm25_at10": 1, "mix_at10": 1, "bm25-context_at10": 1}
    short = recorded.profile("yes", "<answer>cakes</answer>", right, requests)
    assert short["bm25-context_at10"] == 1 and short["bm25_at10"] == 0.5
    ranked = ranking.scores("mix", "cakes", requests)
    assert sorted(ranked, key=ranked.get, reverse=True)[:4] == ["Cafe 20", "Cafe 19", "Cafe 18", "Cafe 1"]
    assert ranking.hit_at(dict.fromkeys("abcd", 0), ("a", "b"), 2) == pytest.approx(5 / 6)


def test_validate_separates_saved_routing_and_offline_visibility(monkeypatch, tmp_path):
    one = turn()
    follow = replace(turn(), id="f1", query="Yes please", right=("Newest",))
    for t, labels in ((one, history.STRESS), (follow, history.METHODS)):
        for label in labels:
            for n in history.TRIES:
                t.shown[label, n] = list(t.requests)
                t.gave_to[label, n] = []
                t.correct[label, n] = False
    monkeypatch.setattr(history, "load", lambda root: ([one], [follow]))
    monkeypatch.setattr(recorded, "SIZES", (5, 6))
    monkeypatch.setattr(recorded, "distractors", lambda: [(f"Shop {i}", f"Ask {i}") for i in range(5)])
    recorded.validate(tmp_path, tmp_path / "summary", seeds=(0, 1))

    def read(name):
        path = tmp_path / "summary" / name
        text = path.read_text()
        assert "Boiler" not in text and "Newest" not in text
        return list(csv.DictReader(text.splitlines()))

    routing, followups, profiles = (read(name) for name in ("routing.csv", "followups.csv", "retrieval.csv"))
    bridge = read("bridge.csv")
    assert {row["metric"] for row in bridge} == {"bm25_at10", "bm25-context_at10", "mix_at10"}
    assert all(row["matched_panels"] == "3" and float(row["hybrid_minus_historical"]) == 0 for row in bridge)
    assert len(routing) == 6 and len(followups) == 3
    assert all(row["right"] == "0" for row in routing + followups)
    assert {r["cohort"] for r in profiles} == {"returning", "single-owner", "follow-up"}
    assert {r["workers"]: int(r["panels"]) for r in profiles} == {"recorded": 1, "5": 2, "6": 2}
    assert all(float(r["bm25_at10"]) == 1 and "right" not in r for r in profiles)
