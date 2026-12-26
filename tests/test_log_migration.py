"""Legacy log ownership is settled before the roster starts changing."""

import json
import multiprocessing
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from server import services
from server.routes import chat as routes
from server.services.execution import AgentRoster, ExecutionAgentLogStore, log_store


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


@pytest.mark.parametrize(
    "initial, updated",
    [([], ["bike-repair"]), (["Flights"], ["Flights", "Bike & Repair"]), ([OWNER, OTHER], ["Bike & Repair"])],
)
def test_unassigned_log_stays_unassigned_when_a_matching_name_joins(tmp_path, roster, initial, updated):
    roster.write_text(json.dumps(initial))
    store = _start(tmp_path)
    roster.write_text(json.dumps(updated))
    newcomer = updated[-1]
    assert newcomer not in store.list_agents()
    assert store.load_recent(newcomer) == []

    store = _start(tmp_path)
    assert newcomer not in store.list_agents()
    store.record_request(newcomer, "Check lights")
    assert _requests(store, newcomer) == ["Check lights"]
    assert newcomer in store.list_agents()
    assert (tmp_path / "bike-repair.log").read_text() == OLD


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


@pytest.mark.parametrize("pending", [False, True], ids=["orphan", "pending-owner"])
def test_partial_clear_cannot_reimport_a_surviving_legacy_log(tmp_path, roster, pending):
    legacy = tmp_path / "bike-repair.log"
    state = tmp_path / log_store._PENDING
    if not pending:
        roster.write_text("[]")
    workers = AgentRoster(roster)
    with patch.object(ExecutionAgentLogStore, "_with_legacy", side_effect=PermissionError):
        store = _start(tmp_path)
        reader = _start(tmp_path)
    assert json.loads(state.read_text()) == ({OWNER: len(OLD.encode())} if pending else {})
    workers.add_agent(OWNER)
    store.record_request(OWNER, "Check brakes")

    unlink = Path.unlink

    def fail_legacy(path, missing_ok=False):
        if path == legacy:
            raise PermissionError("Cannot delete legacy log")
        unlink(path, missing_ok=missing_ok)

    with patch.object(Path, "unlink", fail_legacy):
        with pytest.raises(PermissionError, match="Cannot delete legacy log"):
            store.clear_all()
    assert list(tmp_path.glob("*.log")) == [legacy]
    assert json.loads(state.read_text()) == {}
    assert _requests(store, OWNER) == []
    assert _requests(reader, OWNER) == []
    assert reader.list_agents() == []

    # A second process can start before clear_history's finally block removes the roster.
    restarted = _start(tmp_path)
    assert _requests(restarted, OWNER) == []
    workers.clear()
    restarted.clear_all()
    assert list(tmp_path.iterdir()) == []


def test_clear_all_works_after_the_folder_was_deleted(tmp_path):
    store = ExecutionAgentLogStore(tmp_path / "logs")
    (tmp_path / "logs").rmdir()
    store.clear_all()
    store.record_request(OWNER, "Check brakes")
    assert _requests(store, OWNER) == ["Check brakes"]


def test_normal_reads_and_appends_do_not_reread_the_roster_or_old_log(tmp_path, roster, monkeypatch):
    store = _start(tmp_path)
    reads = []
    original_open = Path.open

    def count_reads(path, mode="r", *args, **kwargs):
        if "r" in mode and path in (roster, tmp_path / "bike-repair.log"):
            reads.append(path.name)
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", count_reads)
    assert _requests(store, OWNER) == ["Replace wheel"]
    store.record_request(OWNER, "Check brakes")
    assert _requests(store, OWNER) == ["Replace wheel", "Check brakes"]
    assert reads == []


def test_registration_after_a_read_only_startup_protects_the_original_owner(tmp_path, roster):
    with patch.object(Path, "replace", side_effect=PermissionError("Read only")):
        store = _start(tmp_path)
        assert _requests(store, OWNER) == ["Replace wheel"]
        assert not list(tmp_path.glob("*.tmp"))
    # The first registration after writes recover must preserve the pre-registration roster.
    AgentRoster(roster).add_agent(OTHER)
    again = _start(tmp_path)
    assert _requests(again, OWNER) == ["Replace wheel"]
    assert not _requests(again, OTHER)


def test_clear_does_not_leave_a_pending_owner_in_another_store(tmp_path, roster):
    with patch.object(Path, "replace", side_effect=PermissionError("Read only")):
        reader = _start(tmp_path)
    assert reader.list_agents() == [OWNER]
    _start(tmp_path).clear_all()
    assert reader.list_agents() == []
    assert not _requests(reader, OWNER)


@pytest.mark.parametrize("damaged", ["{", "[]", '{"Bike Repair": -1}'])
def test_damaged_migration_state_never_reassigns_history_or_hides_new_logs(tmp_path, roster, damaged):
    state = tmp_path / log_store._PENDING
    state.write_text(damaged)
    store = _start(tmp_path)
    store.record_request(OWNER, "Check brakes")
    assert _requests(ExecutionAgentLogStore(tmp_path), OWNER) == ["Check brakes"]
    assert state.read_text() == damaged
    assert (tmp_path / "bike-repair.log").read_text() == OLD


def test_bad_roster_cannot_give_a_new_registration_an_old_log(tmp_path, roster):
    roster.write_text("{")
    AgentRoster(roster).add_agent(OWNER)
    assert AgentRoster(roster).get_agents() == [OWNER]
    assert not _requests(_start(tmp_path), OWNER)


def test_long_names_do_not_require_a_legacy_filename(tmp_path):
    name = "a" * 300
    AgentRoster(tmp_path / "roster.json").add_agent(name)
    store = ExecutionAgentLogStore(tmp_path)
    store.record_request(name, "Check brakes")
    assert _requests(store, name) == ["Check brakes"]


def test_failed_progress_update_retries_without_duplicating_the_copy(tmp_path, roster, monkeypatch):
    replace = Path.replace

    def interrupt(path, target):
        if target.suffix == ".json" and target.exists():
            raise PermissionError("Could not mark the migration complete")
        return replace(path, target)

    with monkeypatch.context() as patcher:
        patcher.setattr(Path, "replace", interrupt)
        store = _start(tmp_path)
        store.record_request(OWNER, "Check brakes")
    # Even if an old client appends before retry, only the original prefix is part of the upgrade.
    (tmp_path / "bike-repair.log").write_text(OLD + "<agent_request>Old client</agent_request>\n")
    again = _start(tmp_path)
    assert _requests(again, OWNER) == ["Replace wheel", "Check brakes"]
    # Once complete, a later edit to the legacy file must not prepend old history a second time.
    (tmp_path / "bike-repair.log").write_text("<agent_request>Another edit</agent_request>\n")
    assert _requests(_start(tmp_path), OWNER) == ["Replace wheel", "Check brakes"]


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
