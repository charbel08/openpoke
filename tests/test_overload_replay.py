"""Chronological memory uses the real scheduler, summary prompt, log renderer and dispatch tools."""

import multiprocessing

import httpx
import pytest

from evals.overload import poke, replay
from evals.overload.models import HAIKU, Ledger, Line, OverBudget
from server.config import get_settings
from server.services.conversation import summarization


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


@pytest.fixture
def model(tmp_path, monkeypatch):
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


def test_replay_indexes_the_original_exchange_after_two_compactions(model):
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
    users = [page for page in model if "<new_user_message>" in page]
    assert [page.count("<agent name=") for page in users] == [0, 1, 2]
    assert "Job 2" not in users[1] and first["raw"] in users[1]
    assert first["raw"] not in users[2] and "Remember through 3" in users[2]
    summaries = [page for page in model if "Existing memory summary:" in page]
    assert "[0] user message: Job 0" in summaries[0] and "[2] agent message: [SUCCESS] Job 0:" in summaries[0]
    assert "Remember through 3 & stop." in summaries[1] and "[4] user message: Job 1" in summaries[1]
    assert trace["conversation"] == poke.play(script)["conversation"]


def test_replay_groups_contiguous_turns_even_without_a_dispatch(model):
    first, second = turns(2)
    trace = replay.play([first, {**second, "topic": "t0", "text": "No handoff"}])
    episode = trace["episodes"]["t0"]
    assert (episode["start"], episode["end"], episode["reports"]) == (0, 5, 1)
    assert "No handoff" in episode["raw"] and "Receipt 1" not in episode["raw"]
    assert [g["names"] for g in episode["gave"]] == [["Job 0"], []]


def test_resume_uses_the_exact_prefix_including_history_and_roster(model, tmp_path, monkeypatch):
    script = turns(5)
    expected = replay.play(script)
    pages = list(model)
    model.clear()
    journal = tmp_path / "checkpoint.jsonl"
    answer = Line.rehearse

    def limit(body):
        if "Job 3" in body["messages"][0]["content"][-1]["text"]:
            raise OverBudget("Stop here")
        return answer(body)

    with monkeypatch.context() as patch:
        patch.setattr(Line, "rehearse", limit)
        with pytest.raises(RuntimeError, match="Stop here"):
            replay.play(script, journal, "pilot")
    assert len(journal.read_text().splitlines()) == 3
    with journal.open("ab") as file:
        file.write(b'{"partial":')
    Line.reset()
    assert replay.play(script, journal, "pilot") == expected
    assert pages == model
    assert replay.play(script, journal, "pilot") == expected and pages == model
    with pytest.raises(ValueError, match="checkpoint"):
        replay.play(script, journal, "other")
    with pytest.raises(ValueError, match="checkpoint"):
        replay.play([*script[:-1], {**script[-1], "text": "Changed"}], journal, "pilot")
    journal.write_text(journal.read_text().replace("Job 1", "Job X"))
    with pytest.raises(ValueError, match="checkpoint"):
        replay.play(script, journal, "pilot")
    assert pages == model


def test_replay_rejects_missed_or_failed_summaries(model, tmp_path, monkeypatch):
    script = turns(2)
    journal = tmp_path / "checkpoint.jsonl"
    with monkeypatch.context() as patch:
        patch.setattr(summarization, "schedule_summarization", lambda: None)
        with pytest.raises(RuntimeError, match="due summary"):
            replay.play(script, journal)
    assert len(journal.read_text().splitlines()) == 1
    answer = Line.rehearse

    def limit(body):
        if not body.get("tools"):
            raise OverBudget("No summary")
        return answer(body)

    monkeypatch.setattr(Line, "rehearse", limit)
    with pytest.raises(OverBudget, match="No summary"):
        replay.play(script, journal)
    assert len(journal.read_text().splitlines()) == 1


def test_replay_validates_before_sending(model, monkeypatch):
    first, second, third = turns(3)
    with pytest.raises(ValueError, match="back in time"):
        replay.play([second, first])
    with pytest.raises(ValueError, match="contiguous"):
        replay.play([first, second, {**third, "topic": "t0"}])
    monkeypatch.setattr(poke, "SUMMARY_EVERY", 0)
    with pytest.raises(ValueError, match="summarization enabled"):
        replay.play([first])
    assert not model


def test_replay_follows_a_report_past_an_acknowledgement(model, monkeypatch):
    answer = Line.rehearse

    def deferred(body):
        response = answer(body)
        if "<new_agent_message>" in model[-1]:
            name, fields = (
                ("send_message_to_user", {"message": "Asking for a second opinion."})
                if len(body["messages"]) == 1
                else ("send_message_to_agent", {"agent_name": "Other", "instructions": "Please check."})
            )
            response["content"] = [{"type": "tool_use", "id": name, "name": name, "input": fields}]
            response["stop_reason"] = "tool_use"
        return response

    monkeypatch.setattr(Line, "rehearse", deferred)
    trace = replay.play(turns(1))
    episode = trace["episodes"]["t0"]
    assert [(g["source"], g["names"]) for g in episode["gave"]] == [("user", ["Job 0"]), ("report", ["Other"])]
    assert "Asking for a second opinion" in episode["raw"] and episode["reports"] == 1
    assert trace["workers"] == ["Job 0", "Other"]


def test_saved_replay_audit_rejects_broken_coverage_even_in_a_forgotten_episode(model):
    from copy import deepcopy

    script = turns(3)
    trace = replay.play(script)
    calls = len(model)
    damaged = deepcopy(trace)
    del damaged["episodes"]["t0"]
    with pytest.raises(ValueError, match="every scripted topic"):
        replay.validate(damaged, script)
    damaged = deepcopy(trace)
    first = damaged["episodes"]["t0"]
    first["raw"] = first["raw"].replace("Receipt 0", "Something else")
    with pytest.raises(ValueError, match="t0: missing, changed"):
        replay.validate(damaged, script)
    damaged = deepcopy(trace)
    damaged["episodes"]["t1"]["start"] -= 1
    with pytest.raises(ValueError, match="overlapping"):
        replay.validate(damaged, script)
    with pytest.raises(ValueError, match="registry"):
        replay.validate({**trace, "workers": trace["workers"][1:]}, script)
    with pytest.raises(ValueError, match="summary is missing"):
        replay.validate({**trace, "summaries": trace["summaries"][1:]}, script)
    with pytest.raises(ValueError, match="Frozen history"):
        replay.validate({**trace, "conversation": trace["conversation"] + "Leak!"}, script)
    assert len(model) == calls


def test_missing_report_skips_approval_even_when_resuming_at_either_boundary(model, tmp_path):
    first, second, third, fourth = turns(4)
    approval = {**second, "topic": first["topic"], "text": "Go ahead and send it."}
    script = [{**first, "text": "No handoff"}, approval, third, fourth]
    journal = tmp_path / "checkpoint.jsonl"
    expected = replay.play(script, journal)
    pages = list(model)
    rows = journal.read_text().splitlines(keepends=True)

    assert len(rows) == len(script) and all(approval["text"] not in page for page in pages)
    episode = expected["episodes"]["t0"]
    assert (episode["reports"], episode["skipped"], episode["end"]) == (0, 1, 1)
    assert approval["text"] not in episode["raw"] and "Receipt 1" not in episode["raw"]
    assert expected["episodes"]["t2"]["start"] == 2 and expected["workers"] == ["Job 2", "Job 3"]

    for completed in (1, 2):
        journal.write_text("".join(rows[:completed]))
        model.clear()
        assert replay.play(script, journal) == expected
        assert pages[1:] == model and journal.read_text() == "".join(rows)

    episode["skipped"] = 0
    with pytest.raises(ValueError, match="skipped"):
        replay.validate(expected, script)
