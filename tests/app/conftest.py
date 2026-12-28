"""What the app tests share. No test calls a real model."""

import pytest

from server.services.execution import get_agent_roster, get_execution_agent_logs, log_store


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
