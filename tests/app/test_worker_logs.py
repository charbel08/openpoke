"""Does each worker keep its own history, including from before this change?"""

import json
import multiprocessing
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from evals.overload import poke
from server import services
from server.routes import chat as routes
from server.services.execution import (
    AgentRoster,
    ExecutionAgentLogStore,
    get_agent_roster,
    get_execution_agent_logs,
    log_store,
)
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


OWNER, OTHER = "Bike Repair", "Bike-Repair"
OLD = "<agent_request>Replace wheel</agent_request>\n"


def _start(directory):
    store = ExecutionAgentLogStore(directory)
    store.claim_old_logs()
    return store


def _requests(store, name):
    return [text for _, _, text in store.load_recent(name)]


@pytest.fixture
def roster(tmp_path, monkeypatch):
    monkeypatch.setattr(log_store, "now_in_user_timezone", lambda _: "2027-01-02 09:00:00")
    (tmp_path / "bike-repair.log").write_text(OLD)
    path = tmp_path / "roster.json"
    path.write_text(json.dumps([OWNER]))
    return path


def test_failed_copy_keeps_history_with_the_original_owner_across_restarts(tmp_path, roster, monkeypatch):
    replace = Path.replace
    failed = []

    def fail_log_replace(path, target):
        if Path(target).suffix == ".log":
            failed.append(target)
            raise PermissionError("Cannot replace log")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_log_replace)
        store = _start(tmp_path)
        assert failed
        assert not list(tmp_path.glob("*.tmp"))
        assert _requests(store, OWNER) == ["Replace wheel"]
        store.record_request(OWNER, "Check brakes")
        roster.write_text(json.dumps([OWNER, OTHER]))
        assert store.load_recent(OTHER) == []
        store.record_request(OTHER, "Check lights")
        assert _requests(store, OWNER) == ["Replace wheel", "Check brakes"]
        assert not list(tmp_path.glob("*.tmp"))

        store = _start(tmp_path)
        assert _requests(store, OWNER) == ["Replace wheel", "Check brakes"]
        assert _requests(store, OTHER) == ["Check lights"]
        assert not list(tmp_path.glob("*.tmp"))

    roster.write_text(json.dumps([OTHER]))
    recovered = _start(tmp_path)
    assert _requests(recovered, OWNER) == ["Replace wheel", "Check brakes"]
    assert _requests(recovered, OTHER) == ["Check lights"]
    assert (tmp_path / "bike-repair.log").read_text() == OLD


def test_clear_all_removes_transcript_drafts_from_earlier_failed_copies(tmp_path, roster):
    store = _start(tmp_path)
    draft = store._log_path(OWNER).with_suffix(".tmp")
    draft.write_text(OLD)
    store.clear_all()
    assert not draft.exists()
    assert not list(tmp_path.glob("*.log"))
    assert _start(tmp_path).load_recent(OWNER) == []


def _append_while_migrating(directory, blocked):
    # Observe real lock contention in another process without relying on scheduling or sleeps.
    import fcntl

    flock = fcntl.flock

    def observe(fd, mode):
        try:
            flock(fd, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            blocked.set()
            flock(fd, mode)

    with patch.object(fcntl, "flock", observe):
        ExecutionAgentLogStore(directory).record_request(OWNER, "Check brakes")


def test_migration_cannot_replace_a_concurrent_append(tmp_path, roster, monkeypatch):
    ctx = multiprocessing.get_context("spawn")
    blocked = ctx.Event()
    writer = ctx.Process(target=_append_while_migrating, args=(tmp_path, blocked))
    replace = Path.replace

    def pause_before_replacing(path, target):
        if target.suffix == ".log":
            writer.start()
            assert blocked.wait(10), "An append could pass the migration before its rename"
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", pause_before_replacing)
    store = _start(tmp_path)
    writer.join(10)
    assert writer.exitcode == 0
    assert _requests(store, OWNER) == ["Replace wheel", "Check brakes"]


def test_bad_roster_cannot_give_a_new_registration_an_old_log(tmp_path, roster):
    roster.write_text("{")
    AgentRoster(roster).add_agent(OWNER)
    assert AgentRoster(roster).get_agents() == [OWNER]
    assert not _requests(_start(tmp_path), OWNER)


def test_clear_all_works_after_the_folder_was_deleted(tmp_path):
    store = ExecutionAgentLogStore(tmp_path / "logs")
    (tmp_path / "logs").rmdir()
    store.clear_all()
    store.record_request(OWNER, "Check brakes")
    assert _requests(store, OWNER) == ["Check brakes"]


def test_clear_history_finishes_and_reports_a_log_it_cannot_delete(tmp_path, roster, monkeypatch):
    workers = AgentRoster(roster)
    workers.add_agent("Flights")
    store = _start(tmp_path)
    store.record_request("Flights", "Book a seat")
    stuck, unlink = store._log_path(OWNER), Path.unlink
    chat, triggers = Mock(), Mock()
    monkeypatch.setattr(routes, "get_conversation_log", lambda: chat)
    monkeypatch.setattr(routes, "get_trigger_service", lambda: triggers)
    monkeypatch.setattr(services, "get_execution_agent_logs", lambda: store)
    monkeypatch.setattr(services, "get_agent_roster", lambda: workers)

    def fail_once(path, missing_ok=False):
        if path == stuck:
            raise PermissionError("Cannot delete log")
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as patcher:
        patcher.setattr(Path, "unlink", fail_once)
        with pytest.raises(PermissionError):
            routes.clear_history()
    assert list(tmp_path.iterdir()) == [stuck]
    assert workers.get_agents() == []
    chat.clear.assert_called_once()
    triggers.clear_all.assert_called_once()

    routes.clear_history()
    assert list(tmp_path.iterdir()) == []
