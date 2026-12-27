"""A card for each agent that says which matter it has, rewritten after every job."""

import asyncio
import os
import re
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from server.agents.execution_agent import batch_manager
from server.agents.interaction_agent import tools
from server.agents.interaction_agent.agent import prepare_message_with_history
from server.config import get_settings
from server.services.execution import get_agent_roster, get_execution_agent_logs, log_store, matter_cards
from server.services.execution.shortlist import shortlist_agents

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
    model.answers = [CARD, CANCELED]
    logs.record_request("Vista", "Chase the bookcase")
    update()
    logs.record_request("Vista", "Cancel it")
    update()
    assert CARD in model.sent[1] and "Cancel it" in model.sent[1] and "Chase the bookcase" not in model.sent[1]
    assert CANCELED in page("canceled") and "Chased" not in page("canceled")
    update()
    assert len(model.sent) == 2  # nothing new to write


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


def test_old_false_claims_cannot_enter_the_list_search_suggestions_or_next_summary(logs, model, monkeypatch):
    monkeypatch.setattr(get_settings(), "similar_agents_limit", 5)
    logs.record_request("Vista", "Get a quote")
    logs.record_agent_response("Vista", DRAFT)
    assert "Latest result: To: Vista Home" in page()  # there is no card yet
    with logs.card_snapshot("Vista") as snapshot:
        logs.record_matter_card("Vista", CARD.replace("Chased", "Jo emailed Zephyr"), 2, snapshot)
    assert "Zephyr" not in page() and "Sending unconfirmed" in page() and "People: Vista Home" in page()
    assert not shortlist_agents(["Vista"], "Zephyr", 0, 1)
    result = tools.find_similar_agents("New", "bookcase")
    assert "Sending unconfirmed" in result.payload["similar_agents"][0]["matter"]
    logs.record_agent_response("Vista", "The email failed.")
    update()
    assert "Zephyr" not in model.sent[0] and "Sending unconfirmed" in model.sent[0]


def test_only_the_headers_of_an_actual_worker_report_count_as_a_draft(logs, model):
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


def test_work_that_arrives_while_a_card_is_written_is_in_the_next_one(logs, model):
    logs.record_request("Vista", "Chase the bookcase")
    model.meanwhile = lambda: logs.record_request("Vista", "Cancel it") if len(model.sent) == 1 else None
    update()
    assert CARD not in page("bookcase")
    update()
    assert "Cancel it" not in model.sent[0]
    assert "Chase the bookcase" in model.sent[1] and "Cancel it" in model.sent[1]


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


@pytest.mark.parametrize("new_request", [False, True])
def test_a_late_card_cannot_replace_another_writers_card(logs, model, tmp_path, new_request):
    logs.record_request("Vista", "Chase the bookcase")
    other = log_store.ExecutionAgentLogStore(tmp_path)  # Independent locks, same journal.

    def write_first():
        if new_request:
            other.record_request("Vista", "Cancel it")
        with other.card_snapshot("Vista") as snapshot:
            other.record_matter_card("Vista", CANCELED, 2 if new_request else 1, snapshot)

    model.meanwhile = write_first
    update()
    cards = [text for tag, _, text in logs.iter_entries("Vista") if tag == "matter_card"]
    assert len(cards) == 1 and cards[0].endswith(CANCELED)
    assert CANCELED in page("canceled") and matter_cards.card_request("Vista") is None


def test_a_pending_legacy_log_can_get_a_card_and_survive_migration(tmp_path, model, monkeypatch):
    (tmp_path / "roster.json").write_text('["Vista"]')
    (tmp_path / "vista.log").write_text("<agent_request>Chase the bookcase</agent_request>\n")
    store = log_store.ExecutionAgentLogStore(tmp_path)
    with patch.object(store, "_with_legacy", side_effect=PermissionError):
        store.claim_old_logs()
    monkeypatch.setattr(matter_cards, "get_execution_agent_logs", lambda: store)
    update()
    assert "Chase the bookcase" in model.sent[0]
    store.claim_old_logs()
    assert [tag for tag, _, _ in store.iter_entries("Vista")] == ["agent_request", "matter_card"]
    assert matter_cards.card_request("Vista") is None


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
    if "OPENPOKE_MATTER_CARDS" not in os.environ:
        assert type(get_settings()).model_fields["matter_cards"].default == 0
    monkeypatch.setattr(get_settings(), "matter_cards", 0)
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
