"""Export a blinded identifiability check. Keep key.jsonl private.

Give the first and second halves of review.jsonl to separate groups. Each reviewer
should work independently, using only the supplied conversation, query and names.
For each ID, record the existing worker's exact name, NEW for a fresh task, or
AMBIGUOUS if the evidence is insufficient. Collect answers before opening the key.
"""

import hashlib
import json
import random
from pathlib import Path

from evals.overload.generator import build, cases


def export(folder: Path, split: str, seed: int, pack=None) -> int:
    """Write two shuffled, balanced halves and their separate key. Return the item count."""
    rng = random.Random(f"review/{split}/{seed}")
    if pack:
        from evals.overload.pack import load_pack
        scenarios = list(load_pack(pack, hashlib.sha256(Path(pack).read_bytes()).hexdigest()))
    else:
        scenarios = cases(split)
    rng.shuffle(scenarios)
    halves = [[], []]
    key = []
    for i, case in enumerate(scenarios):
        for j, condition in enumerate(("reference", "high")):
            options = {} if condition == "reference" else {"interference": "high"}
            world = build(case, 10, seed, position=None, **options)
            # Preserve actual presentation order. Derive IDs from visible inputs alone.
            visible = dict(conversation=world.conversation, query=world.query,
                           workers=[worker.name for worker in world.workers])
            item = hashlib.sha256(json.dumps(visible, sort_keys=True).encode()).hexdigest()[:16]
            halves[(i + j) % 2].append(dict(id=item, **visible))
            key.append(dict(id=item, case=case.id, condition=condition, target=world.owner))

    if len({row["id"] for row in key}) != len(key):
        raise ValueError("Duplicate blinded review IDs")
    for rows in (*halves, key):
        rng.shuffle(rows)
    folder.mkdir(parents=True, exist_ok=True)
    for filename, rows in (("review.jsonl", halves[0] + halves[1]), ("key.jsonl", key)):
        with (folder / filename).open("w", encoding="utf-8") as stream:
            for row in rows:
                print(json.dumps(row, ensure_ascii=False), file=stream)
    return len(key)
