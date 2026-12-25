"""Private case validation and offline CLI integration. No external files or calls."""

import hashlib
import json
from dataclasses import asdict

import pytest

from evals.overload.__main__ import main
from evals.overload.generator import Case, cases
from evals.overload.pack import load_pack


def returning():
    return dict(
        id="canal-01", split="private", context="Cora needs a permit to moor her houseboat.",
        names=["Canal Mooring Permit", "Waterway Office Question", "Canal Fishing Permit"],
        request="Ask the canal office whether I can moor by the bridge.",
        explicit="Follow up with the canal office about a weekend permit.",
        implicit="Can the boat stay there over the weekend?",
        contextual="Ask them about the weekend too.", paraphrase="Would Saturday and Sunday be covered?",
        nearby=[[f"{place} Mooring Permit", f"Get a mooring quote for {place}."]
                for place in "Dock Pier River Harbour Basin Quay Lake Bay Coast".split()],
    )


def fresh():
    return dict(returning(), id="fresh_02", context="Cora wants to learn to row.", names=[], request="",
                explicit="Ask River Club about rowing lessons.", implicit="Can I book a beginner rowing class?",
                contextual="Please ask if they take beginners.", paraphrase="Find an introductory session.")


def write(path, records):
    path.write_text(json.dumps(records), encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_hash_is_rechecked_even_after_success(tmp_path):
    path = tmp_path / "cases.json"
    digest = write(path, [returning(), fresh()])
    loaded = load_pack(str(path), digest)
    assert all(isinstance(case, Case) and isinstance(case.nearby[0], tuple) for case in loaded)
    assert [case.owner for case in loaded] == ["Canal Mooring Permit", None]
    loaded.clear()
    assert len(load_pack(str(path), digest)) == 2
    write(path, [fresh(), returning()])
    with pytest.raises(ValueError, match="SHA256"):
        load_pack(str(path), digest)


@pytest.mark.parametrize("change", [
    {"id": "bad/id"}, {"id": "BAKERY"}, {"split": "dev"}, {"extra": 1},
    {"context": "  "}, {"context": "a\nb"}, {"implicit": "<agent />"}, {"explicit": None},
    {"contextual": returning()["explicit"].upper()}, {"request": ""}, {"names": []},
    {"names": ["Only One Name"]}, {"names": ["Same Name Here", "same name here", "Third Title Here"]},
    {"nearby": []}, {"nearby": ["ab"] * 9},
])
def test_rejects_invalid_case_fields(tmp_path, change):
    path = tmp_path / "cases.json"
    with pytest.raises(ValueError, match="row 1"):
        load_pack(str(path), write(path, [dict(returning(), **change)]))


@pytest.mark.parametrize("column, value", [
    (0, "Two Words"), (0, "One Two Three!"), (0, "Canal Mooring Permit"), (0, "Pier Mooring Permit"),
    (1, " "), (1, "bad\rrequest"), (1, "<tag>"), (1, returning()["request"]), (1, returning()["nearby"][1][1]),
])
def test_rejects_ambiguous_near_misses(tmp_path, column, value):
    path = tmp_path / "cases.json"
    row = returning()
    row["nearby"][0][column] = value
    with pytest.raises(ValueError):
        load_pack(str(path), write(path, [row]))


def test_disallows_duplicate_json_keys_and_relabelled_cases(tmp_path):
    path = tmp_path / "cases.json"
    raw = json.dumps([fresh()]).replace('{"id":', '{"id": "hidden", "id":')
    path.write_bytes(raw.encode())
    with pytest.raises(ValueError, match="Duplicate JSON field"):
        load_pack(str(path), hashlib.sha256(raw.encode()).hexdigest())
    for rows in ([], {}, [dict(fresh(), request="Look up the previous booking.")],
                 [returning(), dict(fresh(), id="CANAL-01")],
                 [fresh(), dict(fresh(), id="copy")],
                 [returning(), dict(returning(), id="copy", context="Another context")],
                 [dict(asdict(cases("dev")[0]), id="private", split="private")]):
        with pytest.raises(ValueError):
            load_pack(str(path), write(path, rows))


def test_private_cli_review_and_report_pin_the_pack(tmp_path):
    path, out, review = tmp_path / "local.json", tmp_path / "run", tmp_path / "review"
    digest = write(path, [returning(), fresh()])
    pack = ["--pack", str(path)]
    main(["review", "--out", str(review), *pack])
    keys = [json.loads(line) for line in (review / "key.jsonl").read_text().splitlines()]
    assert len(keys) == 4
    assert {row["case"] for row in keys} == {"canal-01", "fresh_02"}
    assert len((review / "review.jsonl").read_text().splitlines()) == 4

    run = ["offline", "--out", str(out), "--methods", "full", "--sizes", "10", "100", "--seeds", "7", *pack]
    main(run)
    cfg = json.loads((out / "manifest.json").read_text())["config"]
    assert cfg["split"] == "private" and cfg["pack_sha256"] == digest and not cfg["pack"]
    trials = (out / "trials.jsonl").read_text()
    assert str(path) not in trials
    assert {json.loads(line)["message"] for line in trials.splitlines()} == {"canal-01"}
    report = ["report", str(out)]
    main(report + pack)
    with pytest.raises(SystemExit):
        main(report)
    write(path, [fresh(), returning()])
    for command in (report + pack, run):
        with pytest.raises(SystemExit):
            main(command)
    assert (out / "trials.jsonl").read_text() == trials
