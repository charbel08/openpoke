"""Does the eval work from start to finish, with a stand-in for the model?"""

import csv
import json
import multiprocessing
from collections import Counter
from datetime import datetime, timedelta

import httpx
import pytest

from evals.overload import __main__ as cli, cards, chronicle, chronology, jobs, make, panels, plan, poke, replay
from evals.overload.models import HAIKU, Ledger, Line
from server.config import get_settings


def test_the_whole_run_from_cards_to_scores(data, tmp_path, monkeypatch, capsys):
    """With the free stand-in, from the command line."""
    who, home = plan.group("development")[0], tmp_path / "rehearsal"
    data = {who: {**data["p"], "person": who}}
    monkeypatch.setattr(cli, "HERE", tmp_path)
    monkeypatch.setattr(cli, "cohort", lambda place, ids: data)
    monkeypatch.setenv("OVERLOAD_REHEARSAL_CACHE", "")
    run = ["--rehearse", "--people", who, "--arms", "1000", "--list", "all", "--tries", "1", "--out", str(tmp_path / "out")]
    with pytest.raises(SystemExit):
        cli.main(["run", "--cap", "100", *run])
    assert "Run `cards` for these people first" in capsys.readouterr().err
    cli.main(["cards", "--rehearse", "--people", who, "--cap", "100", "--at-once", "4"])
    assert "1,001 cards for 1,000 workers" in capsys.readouterr().out
    assert len(jobs.read(home / cards.FILE)) == 1000
    cli.main(["run", "--cap", "100", "--at-once", "4", *run])
    cli.main(["score", *run])  # nothing new is bought or needed
    shown = capsys.readouterr().out
    assert all(f"return     {name:<21}" in shown for name in ("Every name", *panels.LISTS))
    assert len(jobs.read(home / "results" / "haiku.jsonl")) == 15 * 2 and not (tmp_path / "out" / "lists.svg").exists()


def _small_plan(who):
    topics = [
        dict(
            id=f"t{i:04}",
            job=f"check order {i}",
            contact="Acme",
            who="shop",
            thing="order",
            at=(datetime(2026, 1, 1, 9) + timedelta(days=i)).isoformat(timespec="minutes"),
        )
        for i in range(1, 41)
    ]
    asks = [
        dict(id=f"{who}-{i:03}", topic=t["id"], kind="return", hint="thing", set=1, similar=[])
        for i, t in enumerate(topics[:20])
    ]
    return dict(person=who, topics=topics, asks=asks)


def test_the_whole_run_of_the_long_chat(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "HERE", tmp_path)
    monkeypatch.setattr(plan, "plan", _small_plan)
    monkeypatch.setattr(make, "plan", _small_plan)
    monkeypatch.setattr(panels, "SIZES", (10, 30))
    monkeypatch.setattr(chronology, "QUOTA", {"waiting": 2, "acted": 2})
    monkeypatch.setattr(chronology, "BLOCK", 2)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    common = ["--experiment", "D", "--chat", "long", "--people", "ellen", "--rehearse"]
    mode = ["--cap", "100", "--at-once", "2"]
    cli.main(["make", *common, *mode])
    home = tmp_path / "rehearsal" / "chronology"
    assert not (tmp_path / "rehearsal" / "people").exists()
    data = chronicle.cohort(["ellen"], home, True)
    p = data["ellen"]
    assert len(p["replay"]["episodes"]) == 40
    assert len(p["replay"]["summaries"]) >= 2
    assert Counter(q["stratum"] for q in p["questions"]) == chronology.QUOTA
    panels_by_q = {q["id"]: p["views"][key] for key, group in chronology.groups(p) for q in group}
    for q in p["questions"]:
        assert q["cycles"] and q["episode"] not in p["conversation"]
        assert panels_by_q[q["id"]]["histories"]["native"] == p["conversation"]
        assert q["episode"] in panels_by_q[q["id"]]["histories"]["original"]
    # The stand-in's summary names the worker of one task in five. Its reviewers go by that name, so they miss the first
    # task, whose worker is called Errands. The request is there word for word, so it can't count as absent.
    found = {q["topic"]: q["retention"] for q in p["questions"]}
    assert found == {"t0001": "unclear", "t0002": "task", "t0004": "task", "t0006": "linked"}
    out = tmp_path / "report"
    cli.main(["offline", *common, "--out", str(out)])
    assert not (out / "results.csv").exists()
    assert len(jobs.read(out / "evidence.jsonl")) == 4
    with pytest.raises(SystemExit):
        cli.main(["score", *common])
    assert "Incomplete D study" in capsys.readouterr().err
    cli.main(["run", *common, *mode, "--out", str(out)])
    assert len(jobs.read(home / "results/haiku.jsonl")) == 4 * 5 * 2 * 3
    with (out / "results.csv").open() as f:
        assert all(int(r["trials"]) == 12 for r in csv.DictReader(f))
    other = tmp_path / "rescore"
    cli.main(["score", *common, "--out", str(other)])
    for path in out.iterdir():
        assert path.read_bytes() == (other / path.name).read_bytes()
    listed = [*common, "--list", "BM25+check+cards", "--out", str(tmp_path / "cards")]
    with pytest.raises(SystemExit):
        cli.main(["run", *listed, *mode])
    assert "Run `cards` for these people first" in capsys.readouterr().err
    cli.main(["cards", *common, *mode])
    written = jobs.read(home / "cards/haiku.jsonl")
    asked = {n for e in p["replay"]["episodes"].values() for g in e["gave"] for n in g["names"]}
    assert {row["key"] for row in written} == {f"ellen/{name}" for name in asked}
    cli.main(["run", *listed, *mode])
    assert len(jobs.read(home / "results/haiku.jsonl")) == 4 * 6 * 2 * 3  # only the new list was asked
    blind = tmp_path / "blind"
    cli.main(["review", *common, "--size", "30", "--out", str(blind)])
    actual = {poke.prompt(**t["input"]) for t in chronicle.tasks(data) if "/native-30/" in t["key"]}
    prompts = jobs.read(blind / "prompts.jsonl")
    assert len(prompts) == 4 and all(set(row) == {"id", "prompt"} and row["prompt"] in actual for row in prompts)
    # Even a newly fingerprinted, hand-edited fixture cannot move ownership or restore an unsummarized episode.
    p["questions"][0]["right"] = ["Wrong"]
    with pytest.raises(ValueError, match="verified historical return"):
        chronology.load(p, "ellen", True)
    (home / "people/ellen.json").write_text(json.dumps({"person": p, "print": "old"}))
    with pytest.raises(ValueError, match="changed"):
        chronicle.cohort(["ellen"], home, True)


@pytest.fixture
def long_chat_model(tmp_path, monkeypatch):
    """Each user/report pair creates four log entries. Keep one such pair in the raw tail."""
    pages = []
    config = get_settings()
    monkeypatch.setattr(httpx, "AsyncClient", httpx.AsyncClient)
    monkeypatch.setattr(poke, "SUMMARY_EVERY", 4)
    monkeypatch.setattr(config, "conversation_summary_tail_size", 4)
    monkeypatch.setattr(Line, "ledger", Ledger(tmp_path / "spend.jsonl", 100, multiprocessing.Value("d", 0)))
    for key in type(config).model_fields:
        if key.endswith("_model") or key == "openrouter_api_key":
            monkeypatch.setattr(config, key, getattr(config, key))
    poke.use(HAIKU)
    Line.reset()

    def answer(body):
        text = "".join(b["text"] for b in body["messages"][0]["content"])
        pages.append(text)
        if not body.get("tools"):
            n = int(text.split("[")[-1].split("]")[0])
            content = [{"type": "text", "text": f"Remember through {n} & stop."}]
        elif "<new_agent_message>" in text:
            content = [{"type": "text", "text": "Thanks."}]
        elif text.endswith("No handoff\n</new_user_message>"):
            content = [{"type": "text", "text": "Can you clarify?"}]
        else:
            job = text.split("<new_user_message>")[1].split("</new_user_message>")[0].strip()
            content = [
                {"type": "tool_use", "id": "notify", "name": "send_message_to_user", "input": {"message": "On it."}},
                {
                    "type": "tool_use",
                    "id": "hand",
                    "name": "send_message_to_agent",
                    "input": {"agent_name": job, "instructions": f"Handle {job}"},
                },
            ]
        stop = "tool_use" if content[0]["type"] == "tool_use" else "end_turn"
        return {"stop_reason": stop, "content": content, "usage": {"input_tokens": 10, "output_tokens": 1}}

    monkeypatch.setattr(Line, "rehearse", answer)
    return pages


def turns(n):
    return [
        {
            "topic": f"t{i}",
            "text": f"Job {i}",
            "report": f"Done & paid\nReceipt {i}.",
            "at": f"2026-01-{i + 1:02}T11:00",
            "back_at": f"2026-01-{i + 1:02}T11:02",
        }
        for i in range(n)
    ]


def test_replay_indexes_the_original_exchange_after_two_compactions(long_chat_model):
    script = turns(3)
    trace = replay.play(script)
    first = trace["episodes"]["t0"]
    assert (first["start"], first["end"], first["reports"]) == (0, 3, 1)
    assert first["raw"] == (
        '<user_message timestamp="2026-01-01 11:00:00">Job 0</user_message>\n'
        '<poke_reply timestamp="2026-01-01 11:00:00">On it.</poke_reply>\n'
        '<agent_message timestamp="2026-01-01 11:02:00">[SUCCESS] Job 0: Done &amp; paid\nReceipt 0.</agent_message>\n'
        '<poke_reply timestamp="2026-01-01 11:02:00">Thanks.</poke_reply>'
    )
    assert trace["workers"] == ["Job 0", "Job 1", "Job 2"]
    assert trace["summaries"] == [
        {"cutoff": 3, "summary": "Remember through 3 & stop."},
        {"cutoff": 7, "summary": "Remember through 7 & stop."},
    ]
    assert trace["cutoff"] == 7 and trace["summary"] == trace["summaries"][-1]["summary"]
    assert trace["conversation"] == (
        "<conversation_summary>Remember through 7 &amp; stop.</conversation_summary>\n" + trace["episodes"]["t2"]["raw"]
    )
    users = [page for page in long_chat_model if "<new_user_message>" in page]
    assert [page.count("<agent name=") for page in users] == [0, 1, 2]
    assert "Job 2" not in users[1] and first["raw"] in users[1]
    assert first["raw"] not in users[2] and "Remember through 3" in users[2]
    summaries = [page for page in long_chat_model if "Existing memory summary:" in page]
    assert "[0] user message: Job 0" in summaries[0] and "[2] agent message: [SUCCESS] Job 0:" in summaries[0]
    assert "Remember through 3 & stop." in summaries[1] and "[4] user message: Job 1" in summaries[1]
    assert trace["conversation"] == poke.play(script)["conversation"]
