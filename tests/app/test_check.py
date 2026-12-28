"""Before Poke makes a new worker, is it shown similar ones? Can it still make a new one?"""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from server.agents.interaction_agent import runtime, tools
from server.config import get_settings
from server.services.execution import get_agent_roster


@pytest.fixture
def turn(monkeypatch):
    """Play one turn of Poke's real loop with these replies. Returns the runtime's result, and what Poke read last."""
    monkeypatch.setattr(get_settings(), "openrouter_api_key", "not used")
    monkeypatch.setattr(runtime, "get_conversation_log", Mock())
    given, seen = [], []

    async def work_for(name, instructions):
        given.append(name)
        return Mock(success=True)

    monkeypatch.setattr(tools, "_EXECUTION_BATCH_MANAGER", Mock(execute_agent=work_for))

    def play(similar, *rounds):
        monkeypatch.setattr(get_settings(), "similar_agents_limit", similar)
        poke, replies = runtime.InteractionAgentRuntime(), iter(rounds)

        async def reply(system_prompt, messages):
            seen[:] = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            calls = [
                {"id": name, "function": {"name": "send_message_to_agent", "arguments": arguments}}
                for name in next(replies, ())
                for arguments in [{"agent_name": name, "instructions": "Find the order, then ask about it"}]
            ]
            return {"choices": [{"message": {"content": "On it", "tool_calls": calls}}]}

        monkeypatch.setattr(poke, "_make_llm_call", reply)

        async def go():
            message = "where is my floor lamp?"
            summary = await poke._run_interaction_loop("", [{"role": "user", "content": message}], message)
            await asyncio.sleep(0)
            return summary

        given.clear()
        return asyncio.run(go()).execution_agents, list(given), list(seen)

    return play


def test_checks_similar_agents_before_creating_one(work, turn):
    work("Ellery Home Order", "2026-01-01 09:00:00", request="Chase the floor lamp")
    work("Boiler", "2027-01-01 09:00:00", request="Book a boiler service")
    used, given, seen = turn(5, ["Lamp Chase"], ["Ellery Home Order"])
    assert used == {"Ellery Home Order"} and given == ["Ellery Home Order"]
    assert get_agent_roster().get_agents() == ["Ellery Home Order", "Boiler"]
    assert seen[0]["result"]["status"] == "not_sent" and "new_agent_created" in seen[1]["result"]
    (card,) = seen[0]["result"]["similar_agents"]
    assert card["name"] == "Ellery Home Order" and card["first_request"] == "Chase the floor lamp"


def test_poke_can_still_create_an_agent_after_the_check(work, turn):
    """Even under another name, because Poke is only asked once per turn."""
    work("Ellery Home Order", "2026-01-01 09:00:00", request="Chase the floor lamp")
    for name in ("Lamp Chase", "Floor Lamp Order"):
        used, given, _ = turn(5, ["Lamp Chase"], [name])
        assert used == {name} and given == [name] and name in get_agent_roster().get_agents()
        get_agent_roster()._agents.remove(name)
        get_agent_roster().save()


def test_several_new_agents_are_all_checked_and_existing_ones_start_at_once(work, turn):
    work("Ellery Home Order", "2026-01-01 09:00:00", request="Chase the floor lamp")
    names = ["Ellery Home Order", "Lamp Chase", "Lamp Refund"]
    _, given, seen = turn(5, names)
    assert given == names[:1] and [r["result"]["status"] for r in seen] == ["submitted", "not_sent", "not_sent"]
    _, given, _ = turn(5, names, names[1:])
    assert given == names


def test_nothing_similar_or_the_check_off_creates_at_once(work, turn):
    work("Boiler", "2026-01-01 09:00:00", request="Book a service")
    assert turn(5, ["Lamp Chase"])[1] == ["Lamp Chase"]
    assert turn(0, ["Floor Lamp"])[1] == ["Floor Lamp"]


@pytest.mark.parametrize("names", [["Lamp", "Dentist"], ["Dentist", "Lamp"]])
def test_parallel_creations_cannot_suggest_each_other(work, turn, names):
    _, given, seen = turn(5, names)
    assert given == names
    assert [r["result"]["status"] for r in seen] == ["submitted", "submitted"]


def _call(tool, **arguments):
    return {"id": tool, "function": {"name": tool, "arguments": arguments}}


def _send(name):
    return _call("send_message_to_agent", agent_name=name, instructions=f"Please handle {name}")


@pytest.fixture
def deferred(work, monkeypatch):
    """Run the public entry points with real tools and capture what reaches the user."""
    work("Lamp", "2026-01-01 09:00:00", request="Buy a lamp")
    settings = get_settings()
    monkeypatch.setattr(settings, "openrouter_api_key", "not used")
    monkeypatch.setattr(settings, "similar_agents_limit", 5)
    log, submit = Mock(), AsyncMock()
    monkeypatch.setattr(runtime, "get_conversation_log", lambda: log)
    monkeypatch.setattr(tools, "get_conversation_log", lambda: log)
    monkeypatch.setattr(tools, "_EXECUTION_BATCH_MANAGER", Mock(execute_agent=submit))

    def play(*responses, proposals=("Lamp chase",), from_worker=False):
        agent = runtime.InteractionAgentRuntime()
        agent._load_conversation_transcript = lambda: ""
        ack = _call("send_message_to_user", message="On it.")
        rounds = [[ack, *map(_send, proposals)], *responses]

        async def reply(*_):
            turn = rounds.pop(0)
            if isinstance(turn, Exception):
                raise turn
            message = {"content": turn} if isinstance(turn, str) else {"tool_calls": turn}
            return {"choices": [{"message": message}]}

        agent._make_llm_call = reply
        act = agent.handle_agent_message if from_worker else agent.execute
        result = asyncio.run(act("Check on the lamp"))
        return result, [args.args[0] for args in log.record_reply.call_args_list], submit.call_count

    return play


@pytest.mark.parametrize(
    "answer",
    [
        [_send("Lamp chase")],
        [_send("Lamp")],
        [_call("send_message_to_agent", agent_name="Lamp chase Oct", instructions="Ask where it is")],
        [_call("send_message_to_agent", agent_name="Lamp", instructions="Chase it, and arrange the return")],
    ],
    ids=["repeats its call", "picks a suggestion", "creates it under another name", "gives both jobs to one worker"],
)
def test_any_work_sent_after_a_check_answers_it(deferred, answer):
    result, replies, submitted = deferred(answer, "", proposals=("Lamp chase", "Lamp return"))
    assert result.success and result.execution_agents_used == submitted == 1
    assert replies == ["On it."]


@pytest.mark.parametrize("from_worker", [False, True])
def test_plain_clarification_after_check_reaches_the_user(deferred, from_worker):
    result, replies, submitted = deferred("Which lamp did you mean?", from_worker=from_worker)
    assert replies == ["On it.", "Which lamp did you mean?"]
    assert result.response == replies[-1] and submitted == 0


@pytest.mark.parametrize("last", ["", "On it.", " On  it. ", RuntimeError("model unavailable"), [None]])
def test_unresolved_check_cannot_silently_keep_an_ack(deferred, last):
    result, replies, submitted = deferred(last)
    assert not result.success and submitted == 0
    assert len(replies) == 2 and "couldn't start" in replies[-1]


def test_failed_retry_preserves_a_clarification_after_an_update(deferred):
    update = _call("send_message_to_user", message="Checking.")
    invalid = _call("send_message_to_agent", agent_name="Lamp", instructions=None)
    text = "I couldn't find that order. Please send the invoice."
    result, replies, submitted = deferred([update, invalid], text)
    assert not submitted and result.response == text
    assert replies == ["On it.", "Checking.", text]


def test_turn_limit_leaves_a_visible_failure(deferred):
    wait = [_call("wait", reason="Waiting")]
    result, replies, submitted = deferred(*[wait] * (runtime.InteractionAgentRuntime.MAX_TOOL_ITERATIONS - 1))
    assert not result.success and not submitted and "couldn't start" in replies[-1]
