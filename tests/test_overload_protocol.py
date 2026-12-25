"""Protocol invariants and paired estimators. No calls to a model provider."""

import csv
import json

import pytest

from evals.overload import live, runner
from evals.overload.__main__ import configuration, main, parser
from evals.overload.experiment import plan, prepare
from evals.overload.protocol import DESIGNS, effects
from evals.overload.ranking import scores
from evals.overload.validation import check_panels, probes, synthetic
from server.agents.interaction_agent import agent


def trials(name, *options):
    return plan(configuration(parser().parse_args([
        "offline", "--experiment", name, "--cases", "choir", "--seeds", "5", *options])))


def test_matched_panels_in_the_actual_server_prompt():
    panels = {}
    for name in DESIGNS:
        for task in trials(name):
            row, w, names, body = prepare(task)
            panels[name, row["size"], row["condition"], row["method"]] = row, w, names, body
            roster = [worker.name for worker in w.workers]
            with live._world(roster), live._panel(names, body):
                page = agent.prepare_message_with_history(w.query, w.conversation)[0]["content"]
                assert runner.roster_stats(page)["shown"] == names
                assert f"<active_agents>\n{body}\n</active_agents>" in page
                assert live.get_agent_roster().get_agents() == roster
    check_panels("choir", panels)
    # An equal-length control with an altered distractor order must fail.
    panels["C", 1000, "reference", "padded"][2].reverse()
    with pytest.raises(ValueError, match="C retained panel"):
        check_panels("choir", panels)


def test_all_dev_designs_and_query_blind_probes():
    designs, profiles = synthetic()
    assert sum(r["trials"] for r in designs) == 12 * 3 * (7 + 4 + 4 + 4)
    assert [r["hard_visible"] for r in designs if r["experiment"] == "A"] == [2] * 7
    assert {r["hard_visible"] for r in designs if r["experiment"] == "B"} == {0, 2, 5, 9}
    assert {r["roster_units"] for r in designs if r["experiment"] == "C"} == {110, 11000}
    assert {(r["owner_in_history"], r["hit"]) for r in designs if r["experiment"] == "D"} == {
        (0, 0), (0, 1), (1, 0), (1, 1)}
    largest = next(p for p in profiles if p["source"] == "synthetic-1000")
    assert largest["workers"] == 1000
    # Regression guard only. The previous five-slot shortcut had 100% inclusion and 89.8% top-1.
    assert largest["grid_hit"] < .2 and largest["grid_rarity_at1"] < .1
    assert max(p["popular_at1"] for p in profiles if p["source"].startswith("interference-")) < .2


def test_fixed_protocol_cli_has_no_offline_accuracy(tmp_path, capsys):
    for name in DESIGNS:
        folder = tmp_path / name
        main(["offline", "--experiment", name, "--cases", "bakery", "--seeds", "0", "--out", str(folder)])
        before = (folder / "design.csv").read_bytes()
        main(["report", str(folder)])
        assert (folder / "design.csv").read_bytes() == before
        assert not (folder / "curves.csv").exists() and not (folder / "effects.csv").exists()
    assert "No model decisions" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["offline", "--experiment", "B", "--sizes", "10"])
    with pytest.raises(SystemExit):
        main(["offline", "--experiment", "D", "--cases", "orchid"])


def test_paired_effects_only_use_complete_cells():
    # Removing the name hurts by one when hidden and by zero when shown.
    rows = [dict(t, correct=int(t["condition"] == "named" or t["method"] == "short"))
            for t in trials("D")]
    hidden, visible, interaction = effects("D", rows)
    assert (hidden["effect"], visible["effect"], interaction["effect"]) == (1, 0, 1)
    # A name that helps by one whether or not the owner is shown leaves no difference between the two.
    same = [dict(r, correct=int(r["condition"] == "named")) for r in rows]
    assert [r["effect"] for r in effects("D", same)] == [1, 1, 0]
    rows[0]["error"] = "interrupted"
    incomplete = effects("D", rows)[-1]
    assert incomplete["pairs"] == 0 and incomplete["expected"] == 1
    assert incomplete["effect"] is None and not incomplete["complete"]
    for name, expected in (("A", 6), ("B", 3), ("C", 5)):
        cells = [dict(t, correct=1) for t in trials(name)]
        contrasts = effects(name, cells)
        assert len(contrasts) == expected and all(c["complete"] and c["effect"] == 0 for c in contrasts)


def test_fake_live_interaction_and_no_single_size_capacity(tmp_path, monkeypatch):
    def execute(path, tasks, version, *_):
        with path.open("w") as stream:
            for t in tasks:
                meta, w, _, _ = prepare(t)
                dispatch = [] if t["condition"] == "masked" and t["method"] == "hidden" else [w.owner]
                print(json.dumps(dict(meta, version=version, cost=0, gave_to=dispatch)), file=stream)

    monkeypatch.setattr(live, "execute", execute)
    main(["live", "--experiment", "D", "--out", str(tmp_path), "--model", "stub", "--cases", "bakery",
          "--cap", "1", "--max-call-cost", ".01"])
    with (tmp_path / "effects.csv").open() as f:
        assert list(csv.DictReader(f))[-1]["effect"] == "1.0"
    with (tmp_path / "curves.csv").open() as f:
        assert all(not row["capacity"] for row in csv.DictReader(f))


def test_rankers_and_control_without_query_terms():
    requests = {n: [(str(i), n)] for i, n in enumerate(("old", "early", "middle", "late", "recent"))}
    ranking = scores("mix", "old", requests)
    assert sorted(ranking, key=ranking.get, reverse=True) == ["recent", "late", "middle", "old", "early"]
    assert scores("bm25", "it", requests, history="old")["old"] == 0
    assert scores("bm25-context", "it", requests, history="<summary>old</summary>")["old"] > 0
    blind = probes("it", "", ("old",), requests)
    assert blind["grid_hit"] == 1 and blind["grid_rarity_at1"] == pytest.approx(.2)


def test_cli_exports_blinded_prompts_without_grades(tmp_path):
    main(["review", "--out", str(tmp_path)])
    assert all("target" not in json.loads(s) for s in (tmp_path / "review.jsonl").read_text().splitlines())
    assert (tmp_path / "key.jsonl").exists()
