"""A card for each agent that says which matter it has, rewritten after every job."""

import asyncio
import re
from types import SimpleNamespace

import pytest

from server.agents.execution_agent import batch_manager
from server.agents.interaction_agent import tools
from server.agents.interaction_agent.agent import prepare_message_with_history
from server.config import get_settings
from server.services.execution import get_agent_roster, get_execution_agent_logs, log_store, matter_cards
from server.services.execution.shortlist import shortlist_agents

CARD = "Matter: Get the late bookcase delivered.\nPeople: Vista Home\nStatus: Chased\nAlso: shelves, place for my books"


@pytest.fixture
def logs(tmp_path, monkeypatch):
    roster, logs = get_agent_roster(), get_execution_agent_logs()
    monkeypatch.setattr(roster, "_roster_path", tmp_path / "roster.json")
    monkeypatch.setattr(roster, "_agents", [])
    monkeypatch.setattr(logs, "_base_dir", tmp_path)
    monkeypatch.setattr(log_store, "now_in_user_timezone", lambda _: "2027-01-04 09:00:00")
    for setting in ("matter_cards", "recent_agents_limit", "matching_agents_limit"):
        monkeypatch.setattr(get_settings(), setting, 1)
    for name in ("Vista", "Flights"):
        roster.add_agent(name)
    return logs


@pytest.fixture
def model(monkeypatch):
    """Answers with the next card, and keeps what it was sent. An exception is raised instead."""
    fake = SimpleNamespace(sent=[], answers=[], meanwhile=lambda: None)

    async def complete(*, model, messages, system, api_key):
        fake.sent.append(messages[0]["content"])
        fake.meanwhile()
        await asyncio.sleep(0)
        answer = fake.answers.pop(0) if fake.answers else CARD
        if isinstance(answer, Exception):
            raise answer
        return {"choices": [{"message": {"content": answer}}]}

    monkeypatch.setattr(matter_cards, "request_chat_completion", complete)
    return fake


def update(name="Vista"):
    asyncio.run(matter_cards.update_matter_card(name))


def page(message="hello"):
    text = prepare_message_with_history(message, "")[0]["content"]
    return text.partition("<active_agents>\n")[2].partition("\n</active_agents>")[0]


def test_the_card_replaces_the_request_and_the_result(logs, model):
    logs.record_request("Vista", "Chase the bookcase")
    logs.record_agent_response("Vista", "Asked the <shop>")
    assert "First request: Chase the bookcase" in page("bookcase")
    update()
    assert "[Monday 04 January 2027, 09:00] Asked to: Chase the bookcase" in model.sent[0]
    assert "Reported: Asked the <shop>" in model.sent[0]
    text = page("bookcase")
    assert CARD in text and "First request" not in text and "Latest result" not in text


def test_shows_the_last_used_agent_and_then_the_card_that_matches_best(logs, model, monkeypatch):
    logs.record_request("Vista", "Chase the bookcase")
    update()
    monkeypatch.setattr(log_store, "now_in_user_timezone", lambda _: "2027-02-01 09:00:00")
    logs.record_request("Flights", "Find flights")
    assert re.findall('name="([^"]*)"', page("any news on my shelves?")) == ["Flights", "Vista"]
    assert re.findall('name="([^"]*)"', page("👍")) == ["Flights"]


def test_the_search_reads_the_card(logs, model, monkeypatch):
    monkeypatch.setattr(get_settings(), "recent_agents_limit", 0)
    logs.record_request("Vista", "Chase the late order and draft an email")
    assert 'name="Vista"' in page("draft")
    message = "so there's a place for my books"
    assert 'name="Vista"' not in page(message)
    update()
    assert 'name="Vista"' in page(message)
    assert 'name="Vista"' not in page("draft")  # how it was told to do the job no longer counts


def test_the_next_card_builds_on_the_last_one(logs, model):
    model.answers = [CARD, "Matter: second"]
    logs.record_request("Vista", "Chase the bookcase")
    update()
    logs.record_request("Vista", "Cancel it")
    update()
    assert CARD in model.sent[1] and "Cancel it" in model.sent[1] and "Chase the bookcase" not in model.sent[1]
    assert "Matter: second" in page("second") and "Vista Home" not in page("second")
    update()
    assert len(model.sent) == 2  # nothing new to write


def test_work_that_arrives_while_a_card_is_written_is_in_the_next_one(logs, model):
    logs.record_request("Vista", "Chase the bookcase")
    model.meanwhile = lambda: logs.record_request("Vista", "Cancel it") if len(model.sent) == 1 else None
    update()
    update()
    assert "Cancel it" not in model.sent[0] and "Cancel it" in model.sent[1]


def test_two_jobs_that_finish_together_make_one_card_at_a_time(logs, model):
    logs.record_request("Vista", "Chase the bookcase")

    async def both():
        await asyncio.gather(*(matter_cards.update_matter_card("Vista") for _ in range(2)))

    asyncio.run(both())
    assert len(model.sent) == 1


@pytest.mark.parametrize("answer", [f"Here is the card:\n\n{CARD}\n", CARD.replace("Matter:", "**Matter:**")])
def test_reads_a_card_with_extra_formatting(logs, model, answer):
    model.answers = [answer]
    logs.record_request("Vista", "Chase the bookcase")
    update()
    assert f'last_used="2027-01-04 09:00:00">\n{CARD}\n</agent>' in page("bookcase")


@pytest.mark.parametrize("answer", [RuntimeError("busy"), "Sorry, I can't", ""])
def test_a_failed_update_keeps_the_old_card_and_is_made_up_for(logs, model, answer):
    model.answers = [CARD, answer, "Matter: third"]
    logs.record_request("Vista", "Chase the bookcase")
    update()
    logs.record_request("Vista", "Cancel it")
    update()
    assert CARD in page("bookcase")
    update()
    assert "Cancel it" in model.sent[2] and "Matter: third" in page("third")


def test_writing_a_card_is_not_a_use_and_stays_out_of_the_agents_own_history(logs, model, monkeypatch):
    logs.record_request("Vista", "Chase the bookcase")
    history = logs.load_transcript("Vista")
    monkeypatch.setattr(log_store, "now_in_user_timezone", lambda _: "2027-02-01 09:00:00")
    update()
    assert logs.load_transcript("Vista") == history
    assert shortlist_agents(["Vista"], "", 1, 0)[0].last_used == "2027-01-04 09:00:00"


def test_off_by_default_and_without_any_trace(logs, model, monkeypatch):
    logs.record_request("Vista", "Chase the bookcase")
    update()
    monkeypatch.setattr(get_settings(), "matter_cards", type(get_settings()).model_fields["matter_cards"].default)
    assert get_settings().matter_cards == 0
    assert "First request: Chase the bookcase" in page("bookcase") and "Matter:" not in page("bookcase")
    monkeypatch.setattr(get_settings(), "recent_agents_limit", 0)
    monkeypatch.setattr(get_settings(), "matching_agents_limit", 0)
    assert page("bookcase") == '<agent name="Vista" />\n<agent name="Flights" />'
    monkeypatch.setattr(get_settings(), "similar_agents_limit", 5)
    assert "matter" not in tools.find_similar_agents("New", "bookcase").payload["similar_agents"][0]


@pytest.mark.parametrize("on", [0, 1])
def test_a_job_does_not_wait_for_its_card(logs, model, monkeypatch, on):
    """Reminders run through the same function, so they get a card too."""
    monkeypatch.setattr(get_settings(), "matter_cards", on)

    async def execute(instructions):
        logs.record_agent_response("Vista", "Done")
        return batch_manager.ExecutionResult("Vista", True, "Done")

    monkeypatch.setattr(batch_manager, "ExecutionAgentRuntime", lambda agent_name: SimpleNamespace(execute=execute))
    manager = batch_manager.ExecutionBatchManager()

    async def dispatched(payload):
        assert not model.sent

    monkeypatch.setattr(manager, "_dispatch_to_interaction_agent", dispatched)

    async def job():
        logs.record_request("Vista", "Chase the bookcase")
        result = await manager.execute_agent("Vista", "Chase the bookcase")
        assert result.success and not model.sent
        await asyncio.gather(*matter_cards._updates)

    asyncio.run(job())
    assert len(model.sent) == on
