"""A worker's exact roster name identifies its history, even when another name has the same slug."""

import asyncio
import importlib
from unittest.mock import AsyncMock

import pytest

from evals.overload import poke
from server.services.execution import ExecutionAgentLogStore, get_agent_roster, get_execution_agent_logs
from server.services.execution.shortlist import shortlist_agents


REFUNDS = ["Fenwick Barlow Refund", "Fenwick & Barlow Refund"]


@pytest.mark.parametrize("names", [REFUNDS, ["Delivery", "delivery"], ["A/B", "A B"], ["가", "\u1100\u1161"]])
def test_exact_names_have_separate_cards_search_and_transcripts(names):
    first, second = names
    entries = [
        ("2027-01-01T09:00", first, "request", "Return the coat"),
        ("2027-01-01T09:01", first, "result", "Printed label"),
        ("2027-01-02T09:00", second, "request", "Repair the umbrella"),
        ("2027-01-02T09:01", second, "result", "Arranged collection"),
    ]
    with poke.workers(names, entries):
        cards = shortlist_agents(names, "", recent=2, matching=0)
        assert [(c.name, c.first_request, c.latest_result) for c in cards] == [
            (second, "Repair the umbrella", "Arranged collection"),
            (first, "Return the coat", "Printed label"),
        ]
        assert shortlist_agents(names, "coat", recent=0, matching=2) == [cards[1]]
        logs = ExecutionAgentLogStore(get_execution_agent_logs()._base_dir)
        assert "umbrella" not in logs.load_transcript(first)
        assert "coat" not in logs.load_transcript(second)
        assert logs.list_agents() == sorted(names)
        logs.clear_all()
        assert logs.list_agents() == []


def test_legacy_history_precedes_new_entries_and_stays_with_its_owner():
    first, second = REFUNDS
    with poke.workers([first], [("2027-01-02T09:00", first, "result", "Printed label")]):
        logs = get_execution_agent_logs()
        legacy = logs._base_dir / "fenwick-barlow-refund.log"
        original = '<agent_request timestamp="2027-01-01 09:00:00">Return the coat</agent_request>\n'
        legacy.write_text(original)
        assert logs.load_recent(second) == []
        (card,) = shortlist_agents([first], "coat", recent=0, matching=1)
        assert (card.first_request, card.latest_result) == ("Return the coat", "Printed label")
        assert logs.list_agents() == [first]

        get_agent_roster().add_agent(second)
        logs.record_request(second, "Repair the umbrella")
        assert [text for _, _, text in logs.load_recent(first)] == ["Return the coat", "Printed label"]
        assert [text for _, _, text in logs.load_recent(second)] == ["Repair the umbrella"]
        assert logs.list_agents() == sorted(REFUNDS)
        assert legacy.read_text() == original
        logs.clear_all()
        assert not list(logs._base_dir.glob("*.log"))


def test_the_server_settles_old_logs_when_it_starts(monkeypatch):
    """Otherwise a new worker with a similar name would cost an old one its memory. Starting twice changes nothing."""
    first, second = REFUNDS
    app, started = importlib.import_module("server.app"), AsyncMock()
    monkeypatch.setattr(app, "get_trigger_scheduler", lambda: started)
    monkeypatch.setattr(app, "get_important_email_watcher", lambda: started)
    with poke.workers([first, "Lamp"], []):
        logs = get_execution_agent_logs()
        old = {name: logs._base_dir / f"{name}.log" for name in ("fenwick-barlow-refund", "lamp", "nobody")}
        for name, path in old.items():
            path.write_text(f'<agent_request timestamp="2027-01-01 09:00:00">Old {name}</agent_request>')  # cut short
        asyncio.run(app._start_trigger_scheduler())
        asyncio.run(app._start_trigger_scheduler())
        get_agent_roster().add_agent(second)
        logs.record_request(second, "Repair the umbrella")
        logs.record_request(first, "Chase it")
        assert [text for _, _, text in logs.load_recent(first)] == ["Old fenwick-barlow-refund", "Chase it"]
        assert [text for _, _, text in logs.load_recent(second)] == ["Repair the umbrella"]
        assert [text for _, _, text in logs.load_recent("Lamp")] == ["Old lamp"]
        assert all(path.read_text().startswith("<agent_request") for path in old.values())
        assert not list(logs._base_dir.glob("*.tmp")) and started.start.await_count == 4


@pytest.mark.parametrize(
    "names, filename",
    [(REFUNDS, "fenwick-barlow-refund.log"), (["가", "\u1100\u1161"], "가.log")],
)
def test_shared_legacy_history_cannot_be_assigned_from_a_partial_roster(names, filename):
    first, second = names
    with poke.workers(names, []):
        logs = get_execution_agent_logs()
        legacy = logs._base_dir / filename
        original = '<agent_request timestamp="2027-01-01 09:00:00">Shared history</agent_request>\n'
        legacy.write_text(original)
        logs.record_request(first, "Return the coat")
        assert "Shared history" not in logs.load_transcript(first)
        assert logs.load_recent(second) == []
        assert poke.listed(poke.short_list([first], "Shared", 0, 1)) == []
        assert logs.list_agents() == [first]
        assert legacy.read_text() == original


@pytest.mark.parametrize("roster", [None, "bad json", "[]"])
def test_unknown_legacy_owner_does_not_hide_new_entries(tmp_path, roster):
    if roster is not None:
        (tmp_path / "roster.json").write_text(roster)
    (tmp_path / "lamp.log").write_text("<agent_request>Old</agent_request>\n")
    logs = ExecutionAgentLogStore(tmp_path)
    logs.record_request("Lamp", "New")
    assert [text for _, _, text in logs.load_recent("Lamp")] == ["New"]


def test_bm25_ties_use_creation_order_even_for_different_query_words():
    names = ["Apricot", "Zucchini"]
    with poke.workers(names, []):
        assert shortlist_agents(names, "apricot zucchini", recent=0, matching=1)[0].name == "Zucchini"
