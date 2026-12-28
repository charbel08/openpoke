"""Does each worker have a correct card, even when writing one goes wrong?"""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from server.agents.execution_agent import batch_manager, runtime
from server.agents.interaction_agent import tools
from server.agents.interaction_agent.agent import prepare_message_with_history
from server.config import get_settings
from server.services.execution import get_agent_roster, get_execution_agent_logs, log_store, matter_cards
from server.services.trigger_scheduler import TriggerScheduler
from server.services.triggers import TriggerRecord

CARD = "Matter: Get the late bookcase delivered.\nPeople: Vista Home\nStatus: Chased\nAlso: shelves, place for my books"
CANCELED = CARD.replace("Chased", "Canceled")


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
        if isinstance(answer, dict):
            return {"choices": [answer]}
        return {"choices": [{"finish_reason": "stop", "message": {"content": answer}}]}

    monkeypatch.setattr(matter_cards, "request_chat_completion", complete)
    return fake


def update(name="Vista"):
    asyncio.run(matter_cards.update_matter_card(name))


def page(message="hello"):
    text = prepare_message_with_history(message, "")[0]["content"]
    return text.partition("<active_agents>\n")[2].partition("\n</active_agents>")[0]


def test_off_by_default_and_without_any_trace(logs, model, monkeypatch):
    logs.record_request("Vista", "Chase the bookcase")
    update()
    if "OPENPOKE_MATTER_CARDS" not in os.environ:
        assert type(get_settings()).model_fields["matter_cards"].default == 0
    monkeypatch.setattr(get_settings(), "matter_cards", 0)
    assert "First request: Chase the bookcase" in page("bookcase") and "Matter:" not in page("bookcase")
    monkeypatch.setattr(get_settings(), "recent_agents_limit", 0)
    monkeypatch.setattr(get_settings(), "matching_agents_limit", 0)
    assert page("bookcase") == '<agent name="Vista" />\n<agent name="Flights" />'
    monkeypatch.setattr(get_settings(), "similar_agents_limit", 5)
    assert "matter" not in tools.find_similar_agents("New", "bookcase").payload["similar_agents"][0]


def test_the_card_replaces_the_request_and_the_result(logs, model):
    logs.record_request("Vista", "Chase the bookcase")
    logs.record_agent_response("Vista", "Asked the <shop>")
    assert "First request: Chase the bookcase" in page("bookcase")
    update()
    assert "[Monday 04 January 2027, 09:00] Asked to: Chase the bookcase" in model.sent[0]
    assert "Reported: Asked the <shop>" in model.sent[0]
    text = page("bookcase")
    assert f'last_used="2027-01-04 09:00:00">\n{CARD}\n</agent>' in text and "First request" not in text and "Latest result" not in text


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
    model.answers = [CARD, CANCELED]
    logs.record_request("Vista", "Chase the bookcase")
    update()
    logs.record_request("Vista", "Cancel it")
    update()
    assert CARD in model.sent[1] and "Cancel it" in model.sent[1] and "Chase the bookcase" not in model.sent[1]
    assert CANCELED in page("canceled") and "Chased" not in page("canceled")
    update()
    assert len(model.sent) == 2  # nothing new to write


@pytest.mark.parametrize("answer", [
    RuntimeError("busy"), "Sorry, I can't", "", "Matter:", "Matter: Order",
    CARD.replace("Status: Chased", "Status: "), CARD + "x" * 900,
    {"finish_reason": "length", "message": {"content": "Matter:"}},
    {"finish_reason": "length", "message": {"content": CARD}},
    {"finish_reason": "content_filter", "message": {"content": CARD}},
    {"finish_reason": "stop", "message": {"content": CARD, "refusal": "No"}},
])
def test_a_failed_update_keeps_the_old_card_and_is_made_up_for(logs, model, answer):
    model.answers = [CARD, answer, CANCELED]
    logs.record_request("Vista", "Chase the bookcase")
    update()
    logs.record_request("Vista", "Cancel it")
    update()
    assert CARD in page("bookcase")
    update()
    assert "Cancel it" in model.sent[2] and CANCELED in page("canceled")


DRAFT = "To: Vista Home (hello@vista.example)\nSubject: Late bookcase\n\nI sent my deposit last week."


@pytest.mark.parametrize("report", [DRAFT, "Draft email:\r\n**To:** Jo\r\nCc: Ian\r\n**Subject:** Late bookcase"])
def test_returning_a_draft_never_confirms_sending(logs, model, report):
    model.answers = [CARD.replace("Chased", "Email sent")] * 3
    logs.record_request("Vista", "Prepare an email for approval")
    logs.record_agent_response("Vista", report)
    update()
    logs.record_request("Vista", "I approve. Send it.")
    update()
    status = "about Late bookcase, returned Monday 04 January 2027, 09:00. Sending unconfirmed."
    assert "Matter: Get the late bookcase delivered." in page() and "Also: shelves, place for my books" in page()
    assert "Status: Email draft to " in page() and status in page()
    assert "Email sent" not in page() and "deposit" not in page()
    assert len(model.sent) == 2 and status in model.sent[1] and "Email sent" not in model.sent[1]
    assert matter_cards.card_request("Vista") is None

    logs.record_agent_response("Vista", "I sent the email to Vista.")
    update()
    assert len(model.sent) == 3 and "Reported: I sent the email" in model.sent[2]
    assert "Status: Email sent" in page()


def test_only_a_real_draft_counts_as_a_draft(logs, model):
    logs.record_request("Vista", DRAFT)
    logs.record_agent_response("Vista", "Sent successfully.\n" + DRAFT)
    update()
    assert len(model.sent) == 1 and CARD in page()
    header = "a" * 99 + " and more"
    long = matter_cards.draft_status(f"Draft:\n\nTo: {header}\nSubject: {header}", "bad date")
    assert len(long) < 300 and long.endswith("a, returned unknown time. Sending unconfirmed.") and "\n" not in long
    assert not matter_cards.draft_status("To: Jo\nSubject: Lamp\nSent: 2027-01-03 17:00", "")
    assert not matter_cards.draft_status("To: Jo\nSubject: Lamp\nStatus: sent", "")
    assert matter_cards.draft_status("To: Jo\nSubject: Lamp\n\nSent: 2027-01-03 17:00", "")


def test_a_draft_keeps_what_the_agent_worked_on_before(logs, model, monkeypatch):
    monkeypatch.setattr(get_settings(), "recent_agents_limit", 0)
    before = "Matter: Refund for the kettle\nPeople: Maya\nStatus: Refund promised\nAlso: burn, order 4471"
    model.answers = [before, before.replace("Maya", "Maya, Fenwick").replace("promised", "sent"), RuntimeError("down")]
    logs.record_request("Vista", "Get the refund for the kettle that burned Maya, order 4471")
    update()
    logs.record_request("Vista", "Now ask Fenwick for a toaster")
    logs.record_agent_response("Vista", "To: Fenwick\nSubject: Toaster\n\nDo you have one?")
    for finish in (lambda: None, update):  # while the update is pending, and once it is done
        finish()
        for message in ("any news on the kettle?", "it's about Maya's burn", "order 4471", "the toaster email"):
            assert 'name="Vista"' in page(message)
        assert "Sending unconfirmed" in page("kettle") and "Refund sent" not in page("kettle")
    logs.record_agent_response("Vista", "To: Fenwick\nSubject: Refund \\1 again\n\nPlease reply.")
    update()  # fails, so only the status can change
    assert "Matter: Refund for the kettle" in page("kettle") and "Refund \\1 again" in page("kettle")


@pytest.mark.parametrize("reuse_name", [False, True])
def test_a_late_card_cannot_restore_cleared_history(logs, model, tmp_path, reuse_name):
    logs.record_request("Vista", "Chase the bookcase")
    logs.record_agent_response("Vista", "Done")

    def reset():
        other = log_store.ExecutionAgentLogStore(tmp_path)
        other.clear_all()
        if reuse_name:  # Same name, entry count, timestamps and file size, but a different matter.
            other.record_request("Vista", "Chase the armchair")
            other.record_agent_response("Vista", "Done")

    model.meanwhile = reset
    update()
    assert len(model.sent) == 1
    if not reuse_name:
        assert not list(tmp_path.glob("*.log"))
        return
    assert "bookcase" not in page("armchair")
    prompt, covered, _ = matter_cards.card_request("Vista")
    assert "armchair" in prompt and "bookcase" not in prompt and covered == 2


def test_two_jobs_that_finish_together_make_one_card_at_a_time(logs, model):
    logs.record_request("Vista", "Chase the bookcase")

    async def both():
        await asyncio.gather(*(matter_cards.update_matter_card("Vista") for _ in range(2)))

    asyncio.run(both())
    assert len(model.sent) == 1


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


@pytest.mark.parametrize("enabled, fails", [(0, False), (1, False), (1, True)])
def test_reminder_card_includes_the_instructions_once(tmp_path, monkeypatch, enabled, fails):
    logs = get_execution_agent_logs()
    monkeypatch.setattr(logs, "_base_dir", tmp_path)
    monkeypatch.setattr(get_settings(), "matter_cards", enabled)
    monkeypatch.setattr(get_settings(), "openrouter_api_key", "unused")
    trigger = TriggerRecord(
        id=3, agent_name="Delivery", payload="Call the warehouse at Westport", status="active",
        created_at="2027-01-04T09:00:00Z", updated_at="2027-01-04T09:00:00Z",
    )
    scheduler = TriggerScheduler()
    scheduler._service = Mock()
    monkeypatch.setattr(batch_manager.ExecutionBatchManager, "_dispatch_to_interaction_agent", AsyncMock())

    worker = AsyncMock(return_value={"choices": [{"message": {"content": "Done"}}]})
    if fails:
        worker.side_effect = RuntimeError("unavailable")
    monkeypatch.setattr(runtime, "request_chat_completion", worker)
    card = "Matter: Delivery\nPeople: Westport\nStatus: Call requested\nAlso: shipment, parcel, order, depot, dispatch"
    writer = AsyncMock(return_value={"choices": [{"finish_reason": "stop", "message": {"content": card}}]})
    monkeypatch.setattr(matter_cards, "request_chat_completion", writer)

    async def fire():
        await scheduler._execute_trigger(trigger)
        await asyncio.gather(*matter_cards._updates)

    asyncio.run(fire())
    assert scheduler._service.record_failure.call_count == int(fails)
    instructions = worker.await_args.kwargs["messages"][0]["content"]
    assert trigger.payload in instructions
    entries = list(logs.iter_entries(trigger.agent_name))
    requests = [text for tag, _, text in entries if tag == "agent_request"]
    if not enabled:
        assert not requests
        writer.assert_not_awaited()
        return
    assert requests == [instructions]
    writer.assert_awaited_once()
    prompt = writer.await_args.kwargs["messages"][0]["content"]
    assert prompt.count(trigger.payload) == 1
    report = "Error: unavailable" if fails else "Done"
    assert prompt.index(f"Asked to: {instructions}") < prompt.index(f"Reported: {report}")
