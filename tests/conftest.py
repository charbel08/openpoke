import pytest

from evals.cases import SavedChat
from server.services.conversation import get_conversation_log, get_working_memory_log
from server.services.execution import get_agent_roster, get_execution_agent_logs


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """Restore the server's singletons after redirecting them to a temporary directory."""
    for obj, name in ((get_agent_roster(), "_roster_path"), (get_agent_roster(), "_agents"),
                      (get_execution_agent_logs(), "_base_dir"), (get_conversation_log(), "_path"),
                      (get_working_memory_log(), "_path")):
        monkeypatch.setattr(obj, name, getattr(obj, name))
    return SavedChat(tmp_path)
