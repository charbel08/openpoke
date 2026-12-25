import multiprocessing

import httpx
import pytest

from evals.overload import poke
from evals.overload.models import HAIKU, ChargeExceeded, Ledger, Line, OverBudget
from server.services.execution import get_agent_roster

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
            "stop_reason": "tool_use",
            "content": blocks or [{"type": "text", "text": "Summary."}],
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
    model[1].append([say("Which one?")])
    assert poke.route("chase it", MOMENT, "", ["A"])["gave_to"] == []


def test_a_failed_request_is_an_error(model, monkeypatch):
    def broken(body):
        raise RuntimeError("no credit")

    monkeypatch.setattr(Line, "rehearse", staticmethod(broken))
    with pytest.raises(RuntimeError, match="no credit"):
        poke.route("chase it", MOMENT, "", ["A"])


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
        return {
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 1, "output_tokens": 1},
            "content": [{"type": "tool_use", "id": "1", "name": "send_message_to_user", "input": {"message": "Hi."}}],
        }

    monkeypatch.setattr(Line, "rehearse", staticmethod(shaky))
    turn = {"topic": "t1", "text": "Job", "report": "", "at": MOMENT, "back_at": MOMENT}
    chat = poke.play([turn])
    assert chat["conversation"].count("<user_message") == 1 and len(calls) > 3


def test_a_played_chat_grows_a_list_and_gets_summaries(model):
    seen, script = model

    def answer(body):
        if not body.get("tools"):
            return []  # OpenPoke asking for a summary
        turn = page(body).rpartition("</active_agents>")[2]
        if "<new_agent_message>" in turn:
            return [say("Here it is.")]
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
    assert '<agent name="Job 38" />\n</active_agents>' in page(seen[-2])
