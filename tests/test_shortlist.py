"""The short list that Poke can see instead of every name: recently used agents, and the best matches for the message."""

import asyncio
import json
import re
from unittest.mock import AsyncMock, Mock

import pytest

from evals.overload import jobs, ranking
from server.agents.interaction_agent import runtime, tools
from server.agents.interaction_agent.agent import prepare_message_with_history
from server.config import get_settings
from server.services.execution import get_agent_roster, get_execution_agent_logs, log_store, shortlist
from server.services.execution.shortlist import _bm25, shortlist_agents


@pytest.fixture
def work(tmp_path, monkeypatch):
    """An empty OpenPoke. Call it to log something for an agent at a given time."""
    roster, logs = get_agent_roster(), get_execution_agent_logs()
    monkeypatch.setattr(roster, "_roster_path", tmp_path / "roster.json")
    monkeypatch.setattr(roster, "_agents", [])
    monkeypatch.setattr(logs, "_base_dir", tmp_path)

    def log(name, at, *, request=None, result=None):
        monkeypatch.setattr(log_store, "now_in_user_timezone", lambda _: at)
        roster.add_agent(name)
        if request is not None:
            logs.record_request(name, request)
        if result is not None:
            logs.record_agent_response(name, result)

    return log


def page(recent, monkeypatch, matching=0, message="hello"):
    monkeypatch.setattr(get_settings(), "recent_agents_limit", recent)
    monkeypatch.setattr(get_settings(), "matching_agents_limit", matching)
    text = prepare_message_with_history(message, "")[0]["content"]
    return text.partition("<active_agents>\n")[2].partition("\n</active_agents>")[0]


def shown(text):
    return re.findall(r'<agent name="([^"]*)"', text)


def test_shows_the_latest_ones_and_says_how_many_are_left_out(work, monkeypatch):
    for day in range(1, 13):
        work(f"Task {day}", f"2027-01-{day:02} 09:00:00", request="Do it")
    work("Task 1", "2027-02-01 09:00:00", request="Do it again")
    text = page(3, monkeypatch)
    assert shown(text) == ["Task 1", "Task 12", "Task 11"]
    assert "Other agents, not shown here: 9." in text
    assert "not shown" not in page(12, monkeypatch)


def test_a_reminder_counts_as_use(work):
    """A reminder starts an agent without a request, and the user may answer it."""
    work("Dentist", "2026-01-05 09:00:00", request="Remind me every January")
    work("Flights", "2026-12-01 09:00:00", request="Find flights", result="Found two")
    work("Dentist", "2027-01-05 09:00:00", result="Time to book the dentist")
    assert [card.name for card in shortlist_agents(["Dentist", "Flights"], "", 1, 0)] == ["Dentist"]


def test_a_card_has_the_first_request_and_the_latest_result(work, monkeypatch):
    work("Lamp", "2027-01-01 09:00:00", request="Chase the <lamp> order\nfor Ellen", result="Asked the shop")
    work("Lamp", "2027-01-02 10:30:00", request="Change the address", result="x" * 500)
    text = page(10, monkeypatch)
    assert '<agent name="Lamp" last_used="2027-01-02 10:30:00">' in text
    assert "First request: Chase the &lt;lamp&gt; order for Ellen\n" in text
    assert f"Latest result: {'x' * 199}…\n" in text
    assert "Change the address" not in text and "Asked the shop" not in text


def test_agents_without_a_result_or_a_log_still_have_a_card(work, monkeypatch):
    work('Older "A&B"', "2027-01-01 09:00:00")
    work("Newer", "2027-01-01 09:00:00")
    work("Busy", "2027-01-01 09:00:00", request="Still going")
    text = page(10, monkeypatch)
    assert shown(text) == ["Busy", "Newer", "Older &quot;A&amp;B&quot;"]
    assert "First request: Still going\n</agent>" in text and 'last_used="never"' in text


def test_adds_an_old_agent_that_matches_the_message(work, monkeypatch):
    """Found by what it was told, not only by its name. An agent that is also recent is shown once."""
    work("Ellery Home Order Chase", "2026-01-01 09:00:00", request="Chase the shop about the late floor lamp")
    work("Ellery Home Lamp Return", "2026-01-02 09:00:00", request="Return the desk lamp")
    work("Boiler", "2026-01-03 09:00:00", request="Book a boiler service")
    work("Museum Lamp Invoice", "2027-01-01 09:00:00", request="Pay the lamp invoice")
    message = "On my late floor lamp order, can it go to the museum?"
    assert shown(page(1, monkeypatch, 0, message)) == ["Museum Lamp Invoice"]
    assert shown(page(1, monkeypatch, 2, message)) == ["Museum Lamp Invoice", "Ellery Home Order Chase"]
    assert shown(page(1, monkeypatch, 10, message)) == [
        "Museum Lamp Invoice",
        "Ellery Home Order Chase",
        "Ellery Home Lamp Return",
    ]


def test_a_message_without_a_match_shows_only_the_recent_ones(work, monkeypatch):
    work("Boiler", "2026-01-01 09:00:00", request="Book a boiler service")
    work("Flights", "2027-01-01 09:00:00", request="Find flights")
    for message in ("Yes, send it", "👍", ""):
        assert shown(page(1, monkeypatch, 10, message)) == ["Flights"]


def test_finds_words_in_any_alphabet(work, monkeypatch):
    work("Zoë's Café", "2026-01-01 09:00:00", request="Réserver une table")
    work("Müller", "2026-01-02 09:00:00", request="حجز طاولة")
    work("Flights", "2027-01-01 09:00:00", request="Find flights")
    assert shown(page(1, monkeypatch, 1, "RÉSERVER encore ?")) == ["Flights", "Zoë&#x27;s Café"]
    assert shown(page(1, monkeypatch, 1, "طاولة")) == ["Flights", "Müller"]


def test_ranks_like_the_search_that_was_measured():
    """The benchmark's own BM25 found the right worker for 92% of old tasks. On plain English both give the same scores."""
    told = {f"Agent {n}": f"order {'lamp ' * (n % 3)}for room {n} from shop {n % 4}" for n in range(12)}
    message = "Is the lamp for room 7 from shop 3 late?"
    measured = ranking.scores("bm25", message, {name: [("", text)] for name, text in told.items()})
    ours = _bm25(message, {name: f"{name} {text}" for name, text in told.items()})
    assert ours == pytest.approx({name: score for name, score in measured.items() if score})


def test_a_hidden_agent_is_reached_by_its_exact_name(work, monkeypatch):
    work("Old", "2026-01-01 09:00:00", request="Do it")
    work("New", "2027-01-01 09:00:00", request="Do it")
    assert shown(page(1, monkeypatch)) == ["New"]
    monkeypatch.setattr(tools, "_EXECUTION_BATCH_MANAGER", Mock(execute_agent=AsyncMock()))

    async def send():
        return tools.send_message_to_agent("Old", "Carry on")

    assert asyncio.run(send()).payload["new_agent_created"] is False
    assert get_agent_roster().get_agents() == ["Old", "New"]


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


def test_checks_share_the_pre_dispatch_cards_only_for_this_batch(work, turn, monkeypatch):
    work("Lamp", "2026-01-01 09:00:00", request="Buy a lamp")
    work("Delivery", "2026-01-02 09:00:00")
    read = Mock(wraps=shortlist._read)
    monkeypatch.setattr(shortlist, "_read", read)
    _, given, seen = turn(5, ["Delivery", "Order", "Order status"])
    assert given == ["Delivery"]
    for result in seen[1:]:
        assert [c["name"] for c in result["result"]["similar_agents"]] == ["Lamp"]
    assert read.call_count == 2
    # The next turn sees the order instructions just sent to Delivery.
    _, _, seen = turn(5, ["Order"])
    assert "Delivery" in [c["name"] for c in seen[0]["result"]["similar_agents"]]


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


@pytest.mark.parametrize("answer", ["It arrives on Friday.", "Which lamp? Tell me and I'll chase it."])
@pytest.mark.parametrize("by_tool", [False, True])
def test_poke_can_answer_a_check_without_sending_work(deferred, answer, by_tool):
    turns = [[_call("send_message_to_user", message=answer)], answer.replace(" ", "  ")] if by_tool else [answer]
    result, replies, submitted = deferred(*turns)
    assert result.success and result.response == answer and submitted == 0
    assert replies == ["On it.", answer]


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


@pytest.mark.parametrize("message", ["On it.", " On it. ", "On\nit."])
def test_repeating_the_ack_does_not_answer_a_check(deferred, message):
    result, replies, submitted = deferred([_call("send_message_to_user", message=message)], "")
    assert not result.success and submitted == 0
    assert replies[:2] == ["On it.", message] and "couldn't start" in replies[-1]


@pytest.mark.parametrize("message", ["", " \n\t", None, 123])
def test_empty_or_invalid_reply_cannot_answer_a_check(deferred, message):
    result, replies, submitted = deferred([_call("send_message_to_user", message=message)], "")
    assert not result.success and result.error == runtime.UNRESOLVED_HANDOFF and submitted == 0
    assert len(replies) == 2 and replies[0] == "On it." and "couldn't start" in replies[-1]


def test_a_draft_answers_a_check(deferred):
    draft = _call("send_draft", to="shop@example.com", subject="Lamp", body="Where is it?")
    result, replies, submitted = deferred([draft], "")
    assert result.success and submitted == 0
    assert replies == ["On it.", "To: shop@example.com\nSubject: Lamp\n\nWhere is it?"]


def test_clarification_tool_is_not_duplicated(deferred):
    result, replies, submitted = deferred([_call("send_message_to_user", message="Which lamp?")], "")
    assert replies == ["On it.", "Which lamp?"] and submitted == 0
    assert result.response == replies[-1]


@pytest.mark.parametrize("text", ["Which lamp?", "Please supply a tracking number."])
def test_another_ack_does_not_hide_a_later_clarification(deferred, text):
    result, replies, submitted = deferred([_call("send_message_to_user", message="Checking.")], text)
    assert replies == ["On it.", "Checking.", text] and submitted == 0
    assert result.response == replies[-1]


def test_invalid_retry_cannot_resolve_a_check(deferred):
    call = _call("send_message_to_agent", agent_name="Lamp", instructions=None)
    result, replies, submitted = deferred([call], "")
    assert not submitted and not result.success and "couldn't start" in replies[-1]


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


def test_off_lists_every_name_as_before(work, monkeypatch):
    assert page(0, monkeypatch) == page(10, monkeypatch) == "None"
    for name in ("B", "A"):
        work(name, "2027-01-01 09:00:00", request="Do it")
    assert page(0, monkeypatch) == '<agent name="B" />\n<agent name="A" />'


@pytest.mark.parametrize(
    "changed",
    [
        "config.py",
        "agents/interaction_agent/agent.py",
        "agents/interaction_agent/runtime.py",
        "agents/interaction_agent/system_prompt.md",
        "agents/interaction_agent/tools.py",
        "services/execution/__init__.py",
        "services/execution/log_store.py",
        "services/execution/matter_cards.py",
        "services/execution/shortlist.py",
    ],
)
def test_published_answers_only_match_the_verified_server(tmp_path, monkeypatch, changed):
    for source in [*jobs.SERVER.rglob("*.py"), *jobs.SERVER.rglob("*.md")]:
        copy = tmp_path / source.relative_to(jobs.SERVER)
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(source.read_bytes())
    monkeypatch.setattr(jobs, "SERVER", tmp_path)
    assert jobs.openpoke.__wrapped__() == jobs.ORIGINAL
    path = tmp_path / changed
    if changed == "agents/interaction_agent/agent.py":
        # The dry run has no ampersand in the user message. This edit changes real prompts.
        path.write_text(path.read_text().replace("body = latest_text.strip()", "body = escape(latest_text.strip())"))
    else:
        path.write_text(path.read_text() + "\n# changed\n")
    assert jobs.openpoke.__wrapped__() != jobs.ORIGINAL
