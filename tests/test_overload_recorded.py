"""The main test on a small made-up chat. Set OPENPOKE_PR1 to also check the recorded one."""

import csv
import json
import os

import pytest

from evals.overload import __main__ as cli, live, recorded, runner
from evals.overload.generator import Worker, neutral_pool
from evals.overload.history import Turn, padded_roster
from server.agents.interaction_agent import agent

OWNER = "Dana Boiler Quote"


def turn(mid="v1", topic="boiler", query="Did Dana send the boiler price?", right=(OWNER,)):
    names = ["Dana Fence Enquiry", OWNER, *(f"Shop{i} Order Enquiry" for i in range(58))]
    requests = {name: [(f"2027-01-{i // 3 + 1:02} 09:00:00", f"Ask {name}")] for i, name in enumerate(names)}
    requests["Newest Order"] = [("2027-03-01 09:00:00", "Ask about the order")]
    chat = '<conversation_summary>Home repairs</conversation_summary>\n<user_message timestamp="2027-02-01 09:00:00">Hi</user_message>'
    return Turn(mid, "2027-03-02 09:00:00", topic, query, chat, right, requests)


@pytest.fixture
def chat(monkeypatch):
    both = {"v1": ("returning", turn()), "f1": ("follow-up", turn("f1", "fence", "Yes please", ("Dana Fence Enquiry",)))}
    monkeypatch.setattr(recorded, "_turns", lambda root: both)
    recorded._roster.cache_clear()
    yield
    recorded._roster.cache_clear()


def test_extra_workers_join_without_disturbing_the_recorded_list():
    t = turn()
    pool = neutral_pool("recorded/v1", 0)
    small, large = (padded_roster(t, 0, size, pool) for size in (250, 1000 - 50))
    assert (len(small), len(large)) == (250, 950)
    assert [n for n in large if n in small] == list(small)
    assert {n: large[n] for n in large if n in t.requests} == t.requests
    assert [n for n in large if n in t.requests] == list(t.requests)
    # Poke would have seen a worker created during the visible conversation.
    assert list(large)[-1] == "Newest Order"
    assert max(log[0][0] for n, log in large.items() if n not in t.requests) < "2027-02-01"
    assert list(padded_roster(t, 1, 250, pool)) != list(small)
    with pytest.raises(ValueError, match="Not enough"):
        padded_roster(t, 0, 1000, pool[:20])


def test_extra_workers_reuse_people_and_job_words_but_are_never_a_fair_answer():
    t = turn()
    extra = [n for n in padded_roster(t, 0, 900, neutral_pool("recorded/v1", 0)) if n not in t.requests]
    assert 0 < sum(n.startswith("Dana ") for n in extra) < len(extra) / 4
    assert sum(n.endswith(" Enquiry") for n in extra) > len(extra) / 2
    # The message shares "Dana" and "boiler" with its worker, so one of the two is not enough to compete.
    pool = [Worker(n, "", f"Ask {n.split()[0]}") for n in ("Omar Boiler Price", "Lena Boiler Visit", "Lena Kite Repair")]
    names = " | ".join(padded_roster(t, 0, len(t.requests) + 2, pool))
    assert "Boiler Price" not in names and "Lena Boiler Visit" in names and "Lena Kite Repair" in names


def test_poke_sees_the_prepared_list_and_can_reach_every_worker(chat):
    config = dict(mode="offline", cases=["v1"], seeds=[0], repeats=1, sizes=[0, 1000], methods=["full", "mix"],
                  top_k=10, pr1="unused")
    for task in recorded.plan(config):
        row, world, names, body = recorded.prepare(task)
        everyone = [w.name for w in world.workers]
        assert len(names) == (10 if task["method"] == "mix" else task["size"] or 61) and len(everyone) == row["workers"]
        with live._world(everyone), live._panel(names, body):
            page = agent.prepare_message_with_history(world.query, world.conversation)[0]["content"]
            assert runner.roster_stats(page)["shown"] == names
            assert live.get_agent_roster().get_agents() == everyone


@pytest.mark.parametrize("gave_to, expected", [
    ([], "no worker"), (["a"], "right"), (["a", "b"], "right"), (["a", "c"], "right + extra"),
    (["c"], "wrong"), (["new"], "duplicate"), (["c", "new"], "wrong")])
def test_marks_follow_pr1(gave_to, expected):
    assert recorded.mark(("a", "b"), ["a", "b", "c"], gave_to) == expected


def test_run_and_report(chat, tmp_path, monkeypatch, capsys):
    """Full loses the returning worker at 1,000, and the mix keeps it. Nothing here calls a model."""
    def execute(path, tasks, version, *_):
        first = [t["listed"] for t in tasks if (t["message"], t["try"]) == ("v1", 1)]
        assert set(first) == {"recorded/full", "1000/full", "1000/mix"} and len(first) == 3
        assert first != ["recorded/full", "1000/full", "1000/mix"]
        with path.open("w") as stream:
            for t in tasks:
                row, world, _, _ = recorded.prepare(t)
                lost = t["message"] == "v1" and t["size"] == 1000 and t["method"] == "full"
                print(json.dumps({**row, "version": version, "cost": 0.25,
                                  "gave_to": ["Somebody New"] if lost else [world.right[0]]}), file=stream)

    monkeypatch.setattr(live, "execute", execute)
    out = str(tmp_path)
    cli.main(["live", "--pr1", "unused", "--out", out, "--model", "stub", "--seeds", "0", "1",
              "--cap", "1", "--max-call-cost", ".01"])
    assert "unused" not in (tmp_path / "manifest.json").read_text() + (tmp_path / "trials.jsonl").read_text()
    assert "$3.00000 known" in capsys.readouterr().out
    with (tmp_path / "results.csv").open() as f:
        results = {(r["messages"], r["workers"], r["method"]): r for r in csv.DictReader(f)}
    assert results["returning", "1000", "full"]["duplicate"] == "2"
    assert {k: float(r["score"]) for k, r in results.items() if k[0] == "all"} == {
        ("all", "recorded", "full"): 1, ("all", "1000", "full"): 0.5, ("all", "1000", "mix"): 1}
    with (tmp_path / "changes.csv").open() as f:
        changes = {(r["messages"], r["before"], r["after"]): float(r["change"]) for r in csv.DictReader(f)}
    assert {k[1:]: v for k, v in changes.items() if k[0] == "all"} == {
        ("recorded/full", "1000/full"): -0.5, ("1000/full", "1000/mix"): 0.5}

    # A paid run stays readable after a code edit, but not if any prompt would now differ.
    monkeypatch.setattr(cli, "version", lambda config: "edited")
    cli.main(["report", out, "--pr1", "unused"])
    with pytest.raises(SystemExit):
        cli.main(["report", out])
    recorded._turns("")["v1"][1].query += "?"
    with pytest.raises(SystemExit):
        cli.main(["report", out, "--pr1", "unused"])
    assert "different prompt" in capsys.readouterr().err


@pytest.mark.parametrize("option", [["--experiment", "A"], ["--sizes", "10"], ["--methods", "hidden"]])
def test_rejects_settings_that_only_fit_made_up_tasks(option, tmp_path):
    with pytest.raises(SystemExit):
        cli.main(["offline", "--pr1", "unused", "--out", str(tmp_path), *option])
    with pytest.raises(SystemExit):
        cli.main(["offline", "--sizes", "0", "--out", str(tmp_path)])


@pytest.mark.skipif(not os.getenv("OPENPOKE_PR1"), reason="set OPENPOKE_PR1 to the pinned PR #1 checkout")
def test_recorded_lists_match_pr1_and_grow_to_a_thousand():
    root = os.environ["OPENPOKE_PR1"]
    turns = recorded._turns(root)
    assert [sum(kind == k for kind, _ in turns.values()) for k in ("returning", "follow-up")] == [94, 18]
    config = dict(mode="offline", cases=[], seeds=[0, 1, 2], repeats=1, top_k=10, pr1=root)
    for t in recorded.plan({**config, "sizes": [0], "methods": ["full", "mix"]}):
        saved = turns[t["message"]][1].shown
        label = t["method"] if t["kind"] == "follow-up" else "stressall"
        if t["kind"] == "follow-up" or t["method"] == "full":
            assert set(recorded.prepare(t)[2]) == set(saved[label, t["try"]])
    for t in recorded.plan({**config, "sizes": [1000], "methods": ["full"], "seeds": [0]}):
        assert recorded.prepare(t)[0]["workers"] == 1000
