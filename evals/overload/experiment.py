"""Matched trials. Only the oracle controls can use the expected handoff to select workers."""

from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import replace
from functools import lru_cache
from html import escape
from pathlib import Path
from time import perf_counter

from evals.overload.generator import World, build, cases
from evals.overload.padding import count, pad, render
from evals.overload.ranking import METHODS as RANKERS, hit_at, scores

PADDED = ("padded", "padded-prose")
ORACLES = ("oracle-only", "oracle-random", "oracle-hard", "short", "hidden", *PADDED)
METHODS = ("full", "random", *RANKERS, *ORACLES, "embedding")
POSITIONS = (0, 25, 50, 75, 100)
RIGHT, DUPLICATE, WRONG, NOBODY, EXTRA = "right", "duplicate", "wrong", "no worker", "right + extra"
CONDITIONS = {
    "reference": {}, "low": {"interference": "low"}, "medium": {"interference": "medium"},
    "high": {"interference": "high"}, "named": {"wording": "contextual"}, "masked": {"wording": "contextual"},
    **{f"pos{p}": {"position": p} for p in POSITIONS},
    **{w: {"wording": w} for w in ("explicit", "paraphrase", "contextual")},
    "generic": {"naming": "generic"}, "misleading": {"naming": "misleading"},
    "recent": {"age": "recent"}, "long": {}, "shuffle": {},
}
# A fixed, unrelated history prefix. The original context remains adjacent to the request.
_HISTORY = "\n".join(
    f'<user_message timestamp="2027-01-{day:02} 09:00:00">Record {value} visitors in the morning count.</user_message>\n'
    f'<poke_reply timestamp="2027-01-{day:02} 09:00:02">The morning count was {value}.</poke_reply>'
    for day, value in enumerate(random.Random(73).sample(range(100, 990), 28), 1)
)


@lru_cache
def _cases(split, pack=None, digest=None):
    if split == "private":
        from evals.overload.pack import load_pack
        return {c.id: c for c in load_pack(pack, digest)}
    return {c.id: c for c in cases(split)}


def plan(config: dict) -> list[dict]:
    """Interleave sizes and methods. The seed changes the world, repeats use the same prompt."""
    split = config["split"]
    pool = _cases(split, config.get("pack"), config.get("pack_sha256"))
    selected = [c for c in pool.values() if not config["cases"] or c.id in config["cases"]]
    if set(config["cases"]) - {c.id for c in selected}:
        raise ValueError(f"Unknown case for {split}. Choose from {', '.join(pool)}")
    tasks = []
    for repeat in range(config["repeats"]):
        for i, seed in enumerate(config["seeds"]):
            for case in selected:
                new = case.owner is None
                if new and (config["mode"] == "offline" or config.get("experiment")):
                    continue
                attempt = repeat * len(config["seeds"]) + i + 1
                block = []
                for condition in config["conditions"]:
                    if new and (condition.startswith("pos") or condition in ("generic", "misleading", "recent", "named", "masked")):
                        continue
                    for size in config["sizes"]:
                        for method in config["methods"]:
                            if new and method in ORACLES:
                                continue
                            block.append({
                                "message": case.id, "listed": f"{condition}/{size}/{method}", "try": attempt,
                                "split": split, "seed": seed, "repeat": repeat + 1, "size": size,
                                "condition": condition, "method": method, "kind": "new" if new else "return",
                                "top_k": config["top_k"], "tokenizer": config.get("tokenizer"),
                                "vectors": config.get("vectors"),
                                "pack": config.get("pack"), "pack_sha256": config.get("pack_sha256"),
                            })
                # Avoid confounding time of dispatch with list size or method in paid runs.
                if config["mode"] == "live":
                    random.Random(f"{case.id}/{attempt}").shuffle(block)
                tasks.extend(block)
    if not tasks:
        raise ValueError("No eligible trials. New tasks need live routing with a non-oracle method.")
    return tasks


@lru_cache(maxsize=32)
def _world(split, mid, size, seed, condition, pack, digest):
    pool = _cases(split, pack, digest)
    world = build(pool[mid], size, seed, **CONDITIONS[condition])
    if condition in ("named", "masked"):
        # Keep the successful handoff in both transcripts. Vary just its source label.
        # The exact name must not otherwise be recoverable verbatim from either input.
        if world.owner.casefold() in (world.conversation + " " + world.query).casefold():
            raise ValueError(f"{mid}: owner already named in the task history or follow-up")
        label = escape(world.owner) if condition == "named" else "Name not recorded"
        trace = f'<agent_message>[SUCCESS] {label}: I have the earlier request.</agent_message>'
        world = replace(world, conversation=world.conversation + "\n" + trace)
    if condition == "long":
        world = replace(world, conversation=_HISTORY + "\n" + world.conversation)
    if condition == "shuffle":
        # Stable priorities preserve nesting. Leave the owner at its original percentile.
        workers = world.workers
        slot = next((i for i, w in enumerate(workers) if w.name == world.owner), len(workers))

        def reorder(side):
            return tuple(sorted(side, key=lambda w: hashlib.sha256(f"{mid}/{seed}/{w.uid}".encode()).digest()))

        world = replace(world, workers=reorder(workers[:slot]) + workers[slot:slot+1] + reorder(workers[slot+1:]))
    return world


def world_for(task: dict) -> World:
    return _world(*(task[k] for k in ("split", "message", "size", "seed", "condition")),
                  task.get("pack"), task.get("pack_sha256"))


@lru_cache(maxsize=1)
def _vectors(filename):
    """Optional offline cosine baseline. The caller supplies vectors for exact strings."""
    vectors = json.loads(Path(filename).read_text())
    normalized = {}
    width = None
    for text, vec in vectors.items():
        length = math.hypot(*vec)
        if not length or not math.isfinite(length) or (width and width != len(vec)):
            raise ValueError("Use finite, nonzero embedding vectors of the same dimension")
        width = len(vec)
        normalized[text] = [x / length for x in vec]
    return normalized


def _rank(world, method, vectors):
    if method == "embedding":
        vec = _vectors(vectors)
        try:
            query = vec[world.query]
            return {w.name: sum(a*b for a, b in zip(query, vec[w.name])) for w in world.workers}
        except KeyError as exc:
            raise ValueError(f"Missing embedding for {exc}") from exc
    requests = {w.name: [(w.at, w.request)] for w in world.workers}
    return scores(method, world.query, requests, history=world.conversation)


def _panel(world, task):
    """Return a concrete panel plus analytical tie-averaged inclusion for the free sweep."""
    method, k = task["method"], min(task["top_k"], task["size"])
    names = [w.name for w in world.workers]
    rng = random.Random(f'panel/{task["message"]}/{task["seed"]}')
    if method == "full":
        return names, 1.0
    if method in ORACLES:
        if world.owner is None:
            raise ValueError("Oracle controls require an existing owner")
        if method == "oracle-only":
            return [world.owner], 1.0
        if method in ("short", "hidden", *PADDED):
            # The first k-1 pool identities are the workers in the nested smaller world.
            # Keep their order and all planted alternatives in the standard ten-name panel.
            selected = [w.name for w in world.workers if w.uid < k-1]
            if method == "hidden":
                if k == len(names):
                    raise ValueError("A hidden panel requires more workers than top-k")
                # Change only the owner's slot. The full dispatch registry stays intact.
                replacement = next(w.name for w in world.workers if w.uid == k-1)
                selected[selected.index(world.owner)] = replacement
                return selected, 0.0
            return selected, 1.0
        if k == len(names):
            return names, 1.0
        # Hold the owner's relative slot fixed across all shortlist controls.
        others = [w.name for w in sorted(world.workers, key=lambda w: w.uid) if w.name != world.owner]
        rng.shuffle(others)
        selected = others[:k-1]
        if method == "oracle-hard":
            # Swap in near misses without moving the retained workers.
            hard = set(world.hard)
            missing = (name for name in others[k-1:] if name in hard)
            for index, name in enumerate(selected):
                if name not in hard:
                    selected[index] = next(missing, name)
        slot = round(names.index(world.owner) * (k-1) / (len(names)-1))
        selected.insert(slot, world.owner)
        return selected, 1.0

    # Use stable identities so changing a title, timestamp or slot doesn't redraw ties.
    ordered = [w.name for w in sorted(world.workers, key=lambda w: w.uid)]
    rng.shuffle(ordered)
    if method == "random":
        return ordered[:k], k / len(names)
    ranking = _rank(world, method, task["vectors"])
    ordered.sort(key=ranking.__getitem__, reverse=True)
    return ordered[:k], hit_at(ranking, (world.owner,), k)


def prepare(task: dict, *, timed: bool = False) -> tuple[dict, World, list[str], str]:
    """Build the exact roster body used by both the offline audit and live renderer."""
    world = world_for(task)
    started = perf_counter()
    names, probability = _panel(world, task)
    roster = render(names)
    if task["method"] in PADDED:
        variant = "prose" if task["method"] == "padded-prose" else "neutral"
        roster = pad([w.name for w in world.workers], names, task["tokenizer"], variant)
    selection_ms = (perf_counter() - started) * 1000
    fingerprint = hashlib.sha256("\0".join([world.conversation, world.query, roster]).encode()).hexdigest()[:16]
    row = {key: value for key, value in task.items() if key not in ("tokenizer", "vectors", "pack")}
    if timed:
        row["selection_ms"] = round(selection_ms, 3)
    row.update(owner=world.owner, owner_in_history=bool(world.owner and escape(world.owner) in world.conversation),
               history_chars=len(world.conversation), visible=len(names), hard_visible=len(set(names).intersection(world.hard)),
               owner_slot=names.index(world.owner) + 1 if world.owner in names else None,
               hit=int(world.owner in names) if world.owner else None,
               expected_hit=probability if world.owner else None, prompt_id=fingerprint,
               roster_chars=len(roster), roster_units=count(roster, task["tokenizer"]))
    return row, world, names, roster


def mark(owner: str | None, workers: list[str], gave_to: list[str]) -> str:
    """`workers` are all that exist, shown to Poke or not. OpenPoke creates a worker for any other name."""
    names = set(gave_to)
    existing = names & set(workers)
    if not names:
        return NOBODY
    if owner is None:
        return WRONG if existing == names else RIGHT if len(names) == 1 else EXTRA
    if owner in names:
        return RIGHT if names == {owner} else EXTRA
    return WRONG if existing else DUPLICATE


def grade(task: dict, row: dict) -> dict:
    """Compare exact dispatch names against the full roster, including hidden workers."""
    world = world_for(task)
    result = mark(world.owner, [w.name for w in world.workers], row["gave_to"])
    return {**row, "mark": result, "correct": int(result == RIGHT)}
