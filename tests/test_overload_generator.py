"""Structural invariants for the controlled roster experiments. No model calls."""

import re
from dataclasses import replace
from datetime import datetime

import pytest

from evals.overload.generator import NOW, SIZES, build, cases


def test_cases_have_distinct_titles_and_disjoint_splits():
    dev, test = cases(), cases("test")
    assert sum(c.owner is not None for c in dev) >= 12
    assert any(c.owner is None for c in dev)
    assert len({c.id for c in dev + test}) == len(dev + test)
    for case in dev + test:
        assert len(case.names) == (3 if case.owner else 0)
        assert bool(case.request) == bool(case.owner)
        assert len(case.nearby) == 9
        titles = [*case.names, *(name for name, _ in case.nearby)]
        assert len(set(titles)) == len(titles)
        assert len({case.explicit, case.implicit, case.contextual, case.paraphrase}) == 4


@pytest.mark.parametrize("interference", ["low", "mixed", "high"])
def test_roster_growth_keeps_the_smaller_world_in_order(interference):
    for case in cases() + cases("test"):
        previous = ()
        for size in SIZES:
            world = build(case, size, 42, interference=interference)
            names = {w.name for w in world.workers}
            assert len(names) == len(world.workers) == size
            start = -1 if world.owner else 0
            assert {w.uid for w in world.workers} == set(range(start, start + size))
            assert len({w.at for w in world.workers}) == size
            assert max(w.at for w in world.workers) < NOW
            assert all(re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+ [A-Z][a-z]+", n) for n in names)
            assert world.owner == case.owner
            assert (world.owner in names) == bool(case.owner)
            assert set(world.hard) == {n for n, _ in case.nearby} & names
            assert len(world.hard) == {"low": 0, "mixed": 2, "high": min(9, size - 1)}[interference]
            previous_names = {w.name for w in previous}
            assert tuple(w for w in world.workers if w.name in previous_names) == previous
            previous = world.workers


def test_interference_only_replaces_matched_distractors():
    for case in cases():
        low, mixed, high = [build(case, 25, 7, interference=value) for value in ("low", "mixed", "high")]
        assert set(mixed.hard) < set(high.hard)
        for a, b, c in zip(low.workers, mixed.workers, high.workers):
            assert a.at == b.at == c.at
            assert a.uid == b.uid == c.uid
            assert (a != b) == (b.name in mixed.hard)
            assert (a != c) == (c.name in high.hard)
            if b.name in mixed.hard:
                assert b == c


def test_position_moves_only_the_owner_and_preserves_nesting():
    case = cases()[0]
    for percentile in (0, 25, 50, 75, 100):
        previous = ()
        for size in SIZES:
            world = build(case, size, 1, position=percentile)
            workers = list(world.workers)
            assert workers.pop(round((size - 1) * percentile / 100)).name == case.owner
            assert workers == [w for w in build(case, size, 1).workers if w.name != case.owner]
            seen = set(previous)
            assert tuple(w for w in world.workers if w in seen) == previous
            previous = world.workers


def test_wording_age_and_title_are_separate_interventions():
    case = cases()[0]
    original = build(case, 25, 8)
    assert original == build(case, 25, 8)
    assert original != build(case, 25, 9)
    for wording in ("explicit", "contextual", "paraphrase"):
        assert build(case, 25, 8, wording=wording) == replace(original, query=getattr(case, wording))
    owner = original.workers[12]
    for naming, name in zip(("generic", "misleading"), case.names[1:]):
        expected = list(original.workers)
        expected[12] = replace(owner, name=name)
        assert build(case, 25, 8, naming=naming) == replace(original, owner=name, workers=tuple(expected))
    recent = build(case, 25, 8, age="recent")
    expected = list(original.workers)
    expected[12] = replace(owner, at=max(w.at for w in recent.workers))
    assert recent == replace(original, workers=tuple(expected))
    assert (datetime.fromisoformat(NOW) - datetime.fromisoformat(owner.at)).days >= 90


def test_new_topic_has_no_hidden_owner():
    for case in cases():
        if case.owner is None:
            world = build(case, 1000, 123)
            assert world.owner is None
            assert world == build(case, 1000, 123, age="recent", position=100, naming="generic")
            assert all(w.request and w.request != case.request for w in world.workers)


def test_longest_request_is_not_a_reliable_shortcut():
    for level in ("low", "mixed", "high"):
        for seed in range(3):
            worlds = (build(c, 10, seed, interference=level) for c in cases() if c.owner)
            for world in worlds:
                owner = next(w for w in world.workers if w.name == world.owner)
                assert owner.uid == -1
                assert any(len(w.request.split()) >= len(owner.request.split())
                           for w in world.workers if w != owner)


@pytest.mark.parametrize("options", [
    {"position": 99}, {"wording": "nearby"}, {"naming": "unknown"},
    {"age": "future"}, {"interference": "medium"},
])
def test_invalid_conditions_do_not_silently_fall_back(options):
    with pytest.raises(ValueError):
        build(cases()[0], 10, 0, **options)
