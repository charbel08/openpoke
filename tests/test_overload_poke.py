import asyncio
import multiprocessing
from unittest.mock import AsyncMock

import httpx
import pytest

from evals.overload import jobs, poke
from evals.overload.models import HAIKU, ChargeExceeded, Ledger, Line, OverBudget
from server.config import get_settings
from server.services.execution import get_agent_roster, get_execution_agent_logs, matter_cards

MOMENT = "2027-09-21T13:18"


@pytest.fixture
def model(tmp_path, monkeypatch):
    """Answers from a list of tool calls, and keeps what it was shown."""
    seen, script = [], []

    def answer(body):
        seen.append(body)
        calls = script.pop(0) if len(script) > 1 else script[0]
        calls = calls(body) if callable(calls) else calls
        blocks = [
            {"type": "tool_use", "id": f"{len(seen)}-{n}", "name": name, "input": values}
            for n, (name, values) in enumerate(calls)
        ]
        return {
            "stop_reason": "tool_use" if blocks else "end_turn",
            "content": blocks if body.get("tools") else [{"type": "text", "text": "Summary."}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }

    monkeypatch.setattr(httpx, "AsyncClient", httpx.AsyncClient)  # put back what poke.use replaces
    poke.use(HAIKU)
    monkeypatch.setattr(Line, "ledger", Ledger(tmp_path / "s.jsonl", 100.0, multiprocessing.Value("d", 0.0)))
    monkeypatch.setattr(Line, "rehearse", staticmethod(answer))
    Line.reset()
    return seen, script


def hand(name, text="do it"):
    return "send_message_to_agent", {"agent_name": name, "instructions": text}


def say(text):
    return "send_message_to_user", {"message": text}


def page(body):
    return "".join(b["text"] for b in body["messages"][0]["content"])


def test_poke_sees_exactly_this_list_and_conversation(model):
    seen, script = model
    before = get_agent_roster().get_agents()
    script.append([say("On it."), hand('B & "C"')])
    answer = poke.route("chase it", MOMENT, "<user_message>earlier</user_message>", ["A", 'B & "C"', "D"])
    assert answer["gave_to"] == ['B & "C"'] and answer["instructions"] == ["do it"] and answer["reply"] == "On it."
    assert page(seen[0]) == (
        "<conversation_history>\n<user_message>earlier</user_message>\n</conversation_history>\n\n"
        '<active_agents>\n<agent name="A" />\n<agent name="B &amp; &quot;C&quot;" />\n<agent name="D" />\n'
        "</active_agents>\n\n<new_user_message>\nchase it\n</new_user_message>"
    )
    assert seen[0]["model"] == HAIKU and len(seen[0]["tools"]) == 4
    assert len(seen) == 1  # it stops once the work is handed over
    assert get_agent_roster().get_agents() == before


def test_an_answer_to_the_wrong_list_is_refused(model, monkeypatch):
    model[1].append([hand("A")])
    monkeypatch.setattr(type(get_agent_roster()), "get_agents", lambda self: ["A"])
    with pytest.raises(RuntimeError, match="not shown the list"):
        poke.route("chase it", MOMENT, "", ["A", "B"])


def test_short_view_and_review_share_one_page_but_real_registry_still_contains_hidden_workers(model):
    seen, script = model
    full = ["A", "Hidden", "B & C"]

    def answer(body):
        assert get_agent_roster().get_agents() == full
        return [hand("Hidden")]

    script.append(answer)
    given = {
        "text": "chase it",
        "moment": MOMENT,
        "conversation": "earlier",
        "names": ["A", "B & C"],
        "registry": full,
        "body": '<agent name="A" />\nneutral neutral\n<agent name="B &amp; C" />',
    }
    preview = poke.prompt(**given)
    assert not seen and "Hidden" not in preview and given["body"] in preview
    assert poke.route(**given)["gave_to"] == ["Hidden"]
    assert page(seen[0]) == preview
    del given["body"]
    assert poke.route(**given)["gave_to"] == ["Hidden"]
    assert page(seen[1]) == poke.prompt(**given) and "Hidden" not in page(seen[1])


def test_unregistered_visible_names_rejected_before_call(model):
    with pytest.raises(RuntimeError, match="unregistered"):
        poke.route("chase it", MOMENT, names=["A"], registry=["B"])
    assert not model[0]


def test_work_handed_over_later_still_counts(model):
    seen, script = model
    script.extend([[say("One moment.")], [hand("New one"), hand("A")]])
    assert poke.route("chase it", MOMENT, "", ["A"])["gave_to"] == ["New one", "A"]
    assert len(seen) == 2


def test_never_handing_over_is_an_answer(model):
    model[1].extend([[say("Which one?")], []])
    assert poke.route("chase it", MOMENT, "", ["A"])["gave_to"] == []


def test_a_failed_request_is_an_error(model, monkeypatch):
    def broken(body):
        raise RuntimeError("no credit")

    monkeypatch.setattr(Line, "rehearse", staticmethod(broken))
    with pytest.raises(RuntimeError, match="no credit"):
        poke.route("chase it", MOMENT, "", ["A"])


@pytest.mark.parametrize("reason", ["max_tokens", "refusal"])
def test_stopped_naming_calls_are_still_build_errors(model, monkeypatch, reason):
    def stopped(body):
        return {"stop_reason": reason, "content": [], "usage": {"input_tokens": 1, "output_tokens": 1}}

    monkeypatch.setattr(Line, "rehearse", stopped)
    with pytest.raises(RuntimeError, match=reason):
        poke.route("Name this task", MOMENT, scored=False)


@pytest.mark.parametrize("error", [ChargeExceeded, OverBudget])
def test_chat_does_not_retry_billing_failures(model, monkeypatch, error):
    calls = []

    def broken(body):
        calls.append(body)
        raise error("stop billing")

    monkeypatch.setattr(Line, "rehearse", staticmethod(broken))
    turn = {"topic": "t1", "text": "Job", "report": "", "at": MOMENT, "back_at": MOMENT}
    with pytest.raises(RuntimeError, match="stop billing"):
        poke.play([turn])
    assert len(calls) == 1


def test_one_failure_does_not_lose_a_chat(model, monkeypatch):
    calls = []

    def shaky(body):
        calls.append(body)
        if len(calls) in (2, 3):
            raise RuntimeError("busy")
        if len(body["messages"]) > 1:
            return {"stop_reason": "end_turn", "content": [], "usage": {"input_tokens": 1, "output_tokens": 1}}
        return {
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 1, "output_tokens": 1},
            "content": [{"type": "tool_use", "id": "1", "name": "send_message_to_user", "input": {"message": "Hi."}}],
        }

    monkeypatch.setattr(Line, "rehearse", staticmethod(shaky))
    turn = {"topic": "t1", "text": "Job", "report": "", "at": MOMENT, "back_at": MOMENT}
    chat = poke.play([turn])
    assert chat["conversation"].count("<user_message") == 1 and len(calls) == 4


def test_a_played_chat_grows_a_list_and_gets_summaries(model):
    seen, script = model

    def answer(body):
        if not body.get("tools"):
            return []  # OpenPoke asking for a summary
        turn = page(body).rpartition("</active_agents>")[2]
        if "<new_agent_message>" in turn:
            return [say("Here it is.")] if len(body["messages"]) == 1 else []
        return [say("On it."), hand(turn.split("\n")[3])]

    script.append(answer)
    turns = [
        {
            "topic": f"t{n}",
            "text": f"Job {n}",
            "report": f"Done {n}.",
            "at": f"2027-09-{n // 20 + 1:02}T08:{n % 20:02}",
            "back_at": f"2027-09-{n // 20 + 1:02}T08:{n % 20:02}",
        }
        for n in range(40)
    ]
    chat = poke.play(turns)
    assert [g["names"] for g in chat["gave"]] == [[f"Job {n}"] for n in range(40)]
    assert chat["gave"][0] == {
        "topic": "t0",
        "text": "Job 0",
        "at": turns[0]["at"],
        "names": ["Job 0"],
        "instructions": ["do it"],
    }
    summaries = [body for body in seen if not body.get("tools")]
    assert len(summaries) == 1  # 160 entries: one summary of the first 100
    assert chat["conversation"].startswith("<conversation_summary>Summary.</conversation_summary>")
    assert "[SUCCESS] Job 39: Done 39." in chat["conversation"] and "Done 1." not in chat["conversation"]
    last_user = next(page(body) for body in reversed(seen) if body.get("tools") and "<new_user_message>" in page(body))
    assert '<agent name="Job 38" />\n</active_agents>' in last_user


def _turns(n):
    days = [f"2027-09-{i + 1:02}" for i in range(n)]
    return [
        {"topic": f"t{i}", "text": f"Job {i}", "report": "Done.", "at": f"{day}T08:00", "back_at": f"{day}T08:02"}
        for i, day in enumerate(days)
    ]


@pytest.mark.parametrize(
    "report",
    [
        [[hand("Second", "book it"), say("Booked.")]],
        [[say("I'll get it booked.")], [hand("Second", "book it")]],
    ],
    ids=["same-response", "notify-then-dispatch"],
)
def test_a_task_passed_on_after_a_report_has_two_owners(model, report):
    """Poke can answer a worker's report by giving the next step to somebody else."""
    seen, script = model
    script.extend([[hand("First")], *report])
    gave = poke.play(_turns(1))["gave"]
    assert [(g["topic"], g["at"][-5:], g["names"], g["instructions"]) for g in gave] == [
        ("t0", "08:00", ["First"], ["do it"]),
        ("t0", "08:02", ["Second"], ["book it"]),
    ]
    assert len(seen) == 1 + len(report)


def test_a_report_can_end_after_notifying_the_user(model):
    seen, script = model
    script.extend([[hand("First")], [say("All done.")], []])
    chat = poke.play(_turns(1))
    assert len(seen) == 3 and seen[-1]["messages"][-1]["content"][0]["type"] == "tool_result"
    assert [g["names"] for g in chat["gave"]] == [["First"]]
    assert chat["conversation"].count("All done.") == 1


def test_a_blank_name_never_reports_back(model):
    seen, script = model
    script.extend([[hand(" ")], [hand(""), hand("Real")], [say("Done.")], []])
    chat = poke.play(_turns(2))
    assert [g["names"] for g in chat["gave"]] == [[" "], ["", "Real"]]
    assert (
        len(seen) == 4 and chat["conversation"].count("[SUCCESS]") == chat["conversation"].count("[SUCCESS] Real:") == 1
    )


def test_a_chat_cannot_go_back_in_time(model):
    first, second = _turns(2)
    with pytest.raises(ValueError, match="back in time"):
        poke.play([first, {**second, "at": first["at"]}])


@pytest.mark.parametrize(
    "error, broken, asked", [(RuntimeError, 1, 2), (RuntimeError, 99, 3), (OverBudget, 99, 1), (ChargeExceeded, 99, 1)]
)
def test_a_chat_without_its_summary_is_not_saved(model, monkeypatch, error, broken, asked):
    """OpenPoke hides this failure. It may be tried again, unless it is about money."""
    tried = []

    def answer(body):
        if not body.get("tools"):
            tried.append(body)
            if len(tried) <= broken:
                raise error("no summary")
            content = [{"type": "text", "text": "Summary."}]
        elif len(body["messages"]) > 1:
            content = []
        else:
            late = "<new_agent_message>" in page(body).rpartition("</active_agents>")[2]
            calls = [say("Done.")] if late else [say("On it."), hand("Worker")]
            content = [{"type": "tool_use", "id": name, "name": name, "input": values} for name, values in calls]
        stop = "tool_use" if content and content[0]["type"] == "tool_use" else "end_turn"
        return {"stop_reason": stop, "content": content, "usage": {"input_tokens": 1, "output_tokens": 1}}

    monkeypatch.setattr(Line, "rehearse", staticmethod(answer))
    row = jobs._work(poke.play, {"key": "ellen", "print": "x", "input": {"turns": _turns(29)}})
    if broken == 1:
        assert "error" not in row and row["conversation"].startswith("<conversation_summary>Summary.")
    else:
        assert row["error"] == f"{error.__name__}: no summary" and "conversation" not in row
    assert len(tried) == asked


def test_a_finished_card_is_accepted_through_the_benchmarks_connection(model, monkeypatch):
    """OpenPoke only saves a card if the model says it finished, so the translated answer has to say so."""
    card = "Matter: Delivery of a bookcase\nPeople: Vista Home\nStatus: Asked for a date\nAlso: shelves, parcel"
    answer = {
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": card}],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    monkeypatch.setattr(Line, "rehearse", staticmethod(lambda body: answer))
    monkeypatch.setattr(get_settings(), "matter_cards", 1)
    with poke._world(["Vista"], summaries=False):
        logs = get_execution_agent_logs()
        logs.record_request("Vista", "Ask when the bookcase arrives")
        asyncio.run(matter_cards.update_matter_card("Vista"))
        assert [text for tag, _, text in logs.iter_entries("Vista") if tag == "matter_card"] == [f"1\n{card}"]


def _card_task():
    work = [[[MOMENT, "Vista", "request", "Chase the bookcase"], ["2027-09-21T13:20", "Vista", "result", "Done"]]]
    return {"key": "x/Vista", "print": "x", "input": {"name": "Vista", "work": work}}


def _answer(text="Matter: Bookcase\nPeople: Vista\nStatus: Asked\nAlso: shelves", reason="end_turn"):
    return {
        "stop_reason": reason,
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


@pytest.mark.parametrize("operation", ["record_request", "record_agent_response", "record_matter_card"])
def test_a_silent_log_write_failure_never_becomes_a_card_refusal(model, monkeypatch, operation):
    monkeypatch.setattr(Line, "rehearse", staticmethod(lambda body: _answer()))
    monkeypatch.setattr(get_execution_agent_logs(), operation, lambda *args: None)
    row = jobs._work(poke.write_cards, _card_task())
    assert "error" in row and "cards" not in row and "refused" not in row
    assert row["used"]["calls"] == int(operation == "record_matter_card")


@pytest.mark.parametrize("operation", ["record_request", "record_matter_card"])
def test_a_cached_card_cannot_silently_fall_back_to_a_preview(monkeypatch, operation):
    monkeypatch.setattr(get_execution_agent_logs(), operation, lambda *args: None)
    log = [(MOMENT, "Vista", "request", "Chase the shop"), (MOMENT, "Vista", "card", "1\nMatter: Shelf")]
    with pytest.raises(RuntimeError, match="(Missing worker history|Failed to persist)"):
        with poke.workers(["Vista"], log):
            pytest.fail("The missing card should stop replay before the list is shown")


@pytest.mark.parametrize("covered", [1, 2])
def test_replaying_a_card_requires_the_full_log_even_if_the_card_is_older(monkeypatch, covered):
    log = [tuple(entry) for entry in _card_task()["input"]["work"][0]]
    log.append((log[covered - 1][0], "Vista", "card", f"{covered}\nMatter: Shelf"))
    with poke.workers(["Vista"], log):
        pass
    monkeypatch.setattr(get_execution_agent_logs(), "record_agent_response", lambda *args: None)
    with pytest.raises(RuntimeError, match="Missing worker history"):
        with poke.workers(["Vista"], log):
            pytest.fail("The missing result should stop replay")


def test_a_failure_before_the_transport_runs_is_not_a_model_refusal(model, monkeypatch):
    monkeypatch.setattr(matter_cards, "request_chat_completion", AsyncMock(side_effect=OSError("bad certificate")))
    row = jobs._work(poke.write_cards, _card_task())
    assert row["error"] == "OSError: bad certificate" and row["used"]["calls"] == 0
    assert "cards" not in row and "refused" not in row


def test_an_error_in_the_provider_envelope_is_not_a_model_refusal(model, monkeypatch):
    broken = {"choices": [{"error": {"message": "unavailable"}, "finish_reason": "error"}]}
    monkeypatch.setattr(matter_cards, "request_chat_completion", AsyncMock(return_value=broken))
    row = jobs._work(poke.write_cards, _card_task())
    assert "Invalid provider response" in row["error"] and "cards" not in row and "refused" not in row


def test_a_model_stop_cannot_hide_a_later_worker_log_error(model, monkeypatch):
    answers = iter([_answer(reason="refusal"), _answer()])
    monkeypatch.setattr(Line, "rehearse", staticmethod(lambda body: next(answers)))

    def failed(*args):
        raise OSError("disk full")

    monkeypatch.setattr(get_execution_agent_logs(), "record_matter_card", failed)
    task = _card_task()
    task["input"]["work"].append([["2027-09-21T13:30", "Vista", "request", "Please try again"]])
    row = jobs._work(poke.write_cards, task)
    assert row["error"] == "OSError: disk full" and row["used"]["calls"] == 2
    assert "cards" not in row and "refused" not in row


def test_card_replay_matches_production_after_bad_responses(model, monkeypatch):
    work = _card_task()["input"]["work"]
    work.extend([[f"2027-09-21T13:{minute}", "Vista", "request", "Check again"]] for minute in range(30, 34))
    replies = [_answer(), _answer("Matter:"), _answer(reason="max_tokens"), _answer(reason="refusal"), _answer()]
    calls = []

    def answer(body):
        calls.append(body)
        return replies[(len(calls) - 1) % len(replies)]

    monkeypatch.setattr(Line, "rehearse", staticmethod(answer))
    with poke._world(["Vista"], summaries=False):
        for job in work:
            poke._record(job)
            with poke._clock(job[-1][0]):
                asyncio.run(matter_cards.update_matter_card("Vista"))
        expected = [text for tag, _, text in get_execution_agent_logs().iter_entries("Vista") if tag == "matter_card"]
    Line.reset()
    row = poke.write_cards("Vista", work)
    assert calls[: len(work)] == calls[len(work) :]
    assert len(expected) == 2 and row["refused"] == 3
    assert row["cards"] == [[work[0][-1][0], expected[0]], [work[-1][-1][0], expected[1]]]
