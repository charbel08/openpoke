"""Reviewers see only one presentation of each dev scenario and no grading metadata."""

import json
import re
from collections import Counter

from evals.overload.generator import build, cases
from evals.overload.review import export


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_blinded_inputs_match_actual_ten_worker_panels(tmp_path):
    dev = {case.id: case for case in cases("dev")}
    total = export(tmp_path, "dev", 7)
    prompts = read(tmp_path / "review.jsonl")
    key = read(tmp_path / "key.jsonl")
    lookup = {row["id"]: row for row in key}
    assert len(lookup) == len(key) == len(prompts) == total == 2 * len(dev)
    assert {row["id"] for row in prompts} == set(lookup)
    assert {(row["case"], row["condition"]) for row in key} == {
        (case, condition) for case in dev for condition in ("reference", "high")
    }
    for item in prompts:
        assert set(item) == {"id", "conversation", "query", "workers"}
        assert re.fullmatch("[0-9a-f]{16}", item["id"])
        answer = lookup[item["id"]]
        case = dev[answer["case"]]
        high = answer["condition"] == "high"
        world = build(case, 10, 7, position=None, interference="high" if high else "mixed")
        assert len(world.hard) == (9 if high else 2)
        assert item["conversation"] == world.conversation and item["query"] == world.query
        assert item["workers"] == [worker.name for worker in world.workers]
        assert answer["target"] == world.owner
        assert answer["target"] in [None, *item["workers"]]

    for half in (prompts[:len(dev)], prompts[len(dev):]):
        answers = [lookup[item["id"]] for item in half]
        assert {row["case"] for row in answers} == set(dev)
        counts = Counter(row["condition"] for row in answers)
        assert abs(counts["high"] - counts["reference"]) <= 1
        assert any(row["target"] is None for row in answers)
        assert any(row["target"] for row in answers)


def test_review_reproduces_the_same_assignment_per_seed(tmp_path):
    def packet(seed):
        folder = tmp_path / str(seed)
        export(folder, "dev", seed)
        return tuple((folder / filename).read_bytes() for filename in ("review.jsonl", "key.jsonl"))

    first = packet(0)
    assert first == packet(0)
    assert first[0] != packet(1)[0]
