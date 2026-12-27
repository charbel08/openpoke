"""Scheduled work bypasses the interaction agent's dispatch tool."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from server.agents.execution_agent import batch_manager, runtime
from server.config import get_settings
from server.services.execution import get_execution_agent_logs, matter_cards
from server.services.trigger_scheduler import TriggerScheduler
from server.services.triggers import TriggerRecord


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
