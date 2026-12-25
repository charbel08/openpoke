"""Structural invariants for the controlled roster experiments. No model calls."""

import re
from collections import Counter
from dataclasses import replace
from datetime import datetime

import pytest

from evals.overload.generator import NOW, SIZES, build, cases, neutral_pool


LEVELS = {"low": 0, "mixed": 2, "medium": 5, "high": 9}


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


@pytest.mark.parametrize("interference", LEVELS)
def test_roster_growth_keeps_the_smaller_world_in_order(interference):
    for case in cases():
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
            assert len(world.hard) == min(LEVELS[interference], size - 1)
            previous_names = {w.name for w in previous}
            assert tuple(w for w in world.workers if w.name in previous_names) == previous
            previous = world.workers


@pytest.mark.parametrize("size", [5, 10, 100, 1000])
def test_interference_only_replaces_matched_distractors(size):
    for case in cases():
        low = build(case, size, 7, interference="low")
        previous = low
        for level, count in LEVELS.items():
            world = build(case, size, 7, interference=level)
            assert set(previous.hard) <= set(world.hard)
            assert (world.query, world.owner, world.conversation) == (low.query, low.owner, low.conversation)
            assert len(world.hard) == min(count, size - 1)
            for a, b in zip(previous.workers, world.workers, strict=True):
                assert (a.at, a.uid) == (b.at, b.uid)
                assert (a != b) == (b.name in world.hard and b.name not in previous.hard)
            previous = world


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
    slot = next(i for i, w in enumerate(original.workers) if w.name == original.owner)
    owner = original.workers[slot]
    for naming, name in zip(("generic", "misleading"), case.names[1:]):
        expected = list(original.workers)
        expected[slot] = replace(owner, name=name)
        assert build(case, 25, 8, naming=naming) == replace(original, owner=name, workers=tuple(expected))
    recent = build(case, 25, 8, age="recent")
    expected = list(original.workers)
    expected[slot] = replace(owner, at=max(w.at for w in recent.workers))
    assert recent == replace(original, workers=tuple(expected))
    assert (datetime.fromisoformat(NOW) - datetime.fromisoformat(owner.at)).days >= 90


def test_new_topic_has_no_hidden_owner():
    for case in cases():
        if case.owner is None:
            world = build(case, 1000, 123)
            assert world.owner is None
            assert world == build(case, 1000, 123, age="recent", position=100, naming="generic")
            assert all(w.request and w.request != case.request for w in world.workers)


def test_random_position_is_broad_and_tracks_one_quantile_through_growth():
    case = cases()[0]
    positions = set()
    for seed in range(64):
        previous = ()
        slots = []
        for size in SIZES:
            world = build(case, size, seed)
            order = tuple(w.uid for w in world.workers)
            older = set(previous)
            assert tuple(uid for uid in order if uid in older) == previous
            slots.append(order.index(-1))
            previous = order
        positions.add(slots[-1])
        # Rounding and preserving quartile cuts can shift the slot by one.
        assert all(abs(slot - size * slots[-1] / SIZES[-1]) <= 2 for size, slot in zip(SIZES, slots))
    assert len(positions) > 50
    assert {p // 250 for p in positions} == {0, 1, 2, 3}


def test_neutral_pool_diversity_and_repeatability():
    pool = neutral_pool("archived-message", 4)
    assert pool == neutral_pool("archived-message", 4)
    assert pool != neutral_pool("archived-message", 5)
    assert len(set(w.name for w in pool)) == len(pool) == 1000
    assert len(set(w.request for w in pool)) == len(pool)
    assert all(w.at < NOW and "{" not in w.request for w in pool)
    assert len({w.name.split()[0] for w in pool}) > 300
    assert len({w.name.split()[1] for w in pool}) > 300
    suffixes = Counter(tuple(w.name.split()[1:]) for w in pool)
    assert len(suffixes) > 900 and max(suffixes.values()) <= 2


def test_old_blind_shortcuts_are_uninformative_on_large_reference_rosters():
    # Before, the owner was always in one of five positions, and almost all
    # background names reused one of 48 suffixes. Check both without the query.
    grid = {round(999 * i / 4) for i in range(5)}
    in_grid = 0
    for case in cases():
        if not case.owner:
            continue
        for seed in range(3):
            world = build(case, 1000, seed)
            owner = next(w for w in world.workers if w.name == world.owner)
            in_grid += world.workers.index(owner) in grid
            counts = Counter(tuple(w.name.split()[1:]) for w in world.workers)
            assert sum(count == 1 for count in counts.values()) > 850
            assert any(len(w.request.split()) >= len(owner.request.split())
                       for w in world.workers if w != owner)
    assert in_grid <= 3


@pytest.mark.parametrize("options", [
    {"position": 99}, {"wording": "nearby"}, {"naming": "unknown"},
    {"age": "future"}, {"interference": "unknown"},
])
def test_invalid_conditions_do_not_silently_fall_back(options):
    with pytest.raises(ValueError):
        build(cases()[0], 10, 0, **options)
