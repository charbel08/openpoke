"""Exercise the generated replay with a fake experiment and a fake provider."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest

from evals.overload import experiment, live, runner
from evals.overload.generator import NOW
from evals.overload.runner import read_answers
from evals.overload.padding import render
from server.agents.interaction_agent import tools
from server.config import get_settings
from server.logging_config import logger
from server.services.conversation import get_conversation_log, get_working_memory_log
from server.services.execution import get_agent_roster, get_execution_agent_logs


NAMES = ["A & B", *(f"Worker {i}" for i in range(1, 1000))]
TASK = {"message": "c01", "listed": "1000/padded", "try": 1}


def prepare(task, *, timed):
    assert timed
    owner = NAMES[-1] if task["message"] == "c01" else None
    world = SimpleNamespace(query="Any news?", conversation="Earlier history", at=NOW,
                            right=(owner,) if owner else (), workers=tuple(SimpleNamespace(name=n) for n in NAMES))
    metadata = {**task, "size": len(NAMES), "method": "custom", "owner": owner, "selection_ms": 0.5}
    visible = NAMES if task["listed"] == "1000/full" else [NAMES[0]]
    return metadata, world, visible, render(visible) + "\nneutral padding"


def handover(name):
    call = {"id": "1", "function": {"name": "send_message_to_agent",
                                    "arguments": {"agent_name": name, "instructions": "Check for replies"}}}
    return {"choices": [{"message": {"tool_calls": [call]}}], "usage": {"cost": 0.004, "prompt_tokens": 42}}


@pytest.fixture
def provider(tmp_path, monkeypatch):
    replies, prompts, created = [], [], []
    settings = get_settings()
    dispatch = tools.send_message_to_agent

    def capture(*args, **kwargs):
        result = dispatch(*args, **kwargs)
        created.append(result.payload["new_agent_created"])
        return result

    async def post(self, url, json, **kwargs):
        prompts.append(json["messages"][1]["content"])
        assert get_agent_roster().get_agents() == NAMES
        assert get_execution_agent_logs().list_agents() == []
        assert list(get_conversation_log().iter_entries()) == [("user_message", NOW, "Any news?")]
        value = replies.pop(0)
        if isinstance(value, Exception):
            raise value
        return httpx.Response(200, json=value, request=httpx.Request("POST", url))

    # Use one worker in this interpreter so the same patches cover the initializer and the paid path.
    monkeypatch.setattr(live, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(experiment, "prepare", prepare)
    monkeypatch.setattr(tools, "send_message_to_agent", capture)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    for obj, attr in ((httpx, "AsyncClient"), (tools, "_EXECUTION_BATCH_MANAGER"), (logger, "level"),
                      (runner._Meter, "stop_event"), *((settings, key) for key in type(settings).model_fields)):
        monkeypatch.setattr(obj, attr, getattr(obj, attr))
    # Never touch the developer's own OpenPoke files.
    for obj, attr, name in ((get_agent_roster(), "_roster_path", "roster.json"),
                            (get_execution_agent_logs(), "_base_dir", ""),
                            (get_conversation_log(), "_path", "chat.txt"),
                            (get_working_memory_log(), "_path", "memory.txt")):
        monkeypatch.setattr(obj, attr, tmp_path / name)
    settings.openrouter_api_key = "stand-in"
    return replies, prompts, created


def test_panel_changes_visibility_only_and_uses_actual_prompt_for_hits(provider, tmp_path):
    replies, prompts, created = provider
    replies.extend([handover(NAMES[-1]), handover(NAMES[-1]), handover("New worker")])
    path = tmp_path / "live.jsonl"
    tasks = [TASK, {**TASK, "listed": "1000/full"}, {**TASK, "message": "new"}]
    original = get_agent_roster().get_agents()
    assert live.execute(path, tasks, "v1", "fake", 1, 0.004, 1) == "Finished."
    assert get_agent_roster().get_agents() == original
    assert created == [False, False, True]
    assert 'name="A &amp; B" />\nneutral padding\n</active_agents>' in prompts[0]
    assert NAMES[-1] not in prompts[0] and NAMES[-1] in prompts[1]
    assert "Earlier history" in prompts[0] and "Any news?" in prompts[0]
    rows = read_answers(path)
    assert [r["hit"] for r in rows] == [0, 1, None]
    assert [r["visible"] for r in rows] == [1, 1000, 1]
    assert [r["gave_to"] for r in rows] == [[NAMES[-1]], [NAMES[-1]], ["New worker"]]
    assert rows[0]["roster_chars"] < rows[1]["roster_chars"]
    assert all(r["selection_ms"] == 0.5 for r in rows)
    assert all("shown" not in r and r["model"] == "fake" and r["latency_ms"] >= 0 for r in rows)
    assert all((r["cost"], r["calls"], r["prompt_tokens"]) == (0.004, 1, 42) for r in rows)
    assert "Worker 500" not in path.read_text()


def test_resume_retries_only_the_failed_condition_and_reserves_unknown_cost(provider, tmp_path):
    replies, prompts, _ = provider
    replies.extend([handover(NAMES[0]), httpx.ReadTimeout("timeout"), handover(NAMES[0])])
    path = tmp_path / "live.jsonl"
    tasks = [TASK, {**TASK, "listed": "1000/full"}]
    assert live.execute(path, tasks, "v1", "fake", 0.008, 0.004, 1).startswith("Stopped")
    first, failed = read_answers(path)
    assert first["gave_to"] == [NAMES[0]]
    assert failed["unknown_cost"] == 0.004 and "error" in failed and "gave_to" not in failed
    assert live.execute(path, tasks, "v1", "fake", 0.011, 0.004, 1).startswith("Stopped")
    assert len(prompts) == 2
    assert live.execute(path, tasks, "v1", "fake", 0.012, 0.004, 1) == "Finished."
    assert len(prompts) == 3 and prompts[1] == prompts[2]
    with pytest.raises(SystemExit, match="other code"):
        live.execute(path, tasks, "v2", "fake", 1, 0.004, 1)


def test_duplicate_trial_keys_rejected_before_dispatch(provider, tmp_path):
    with pytest.raises(ValueError, match="duplicate"):
        live.execute(tmp_path / "live.jsonl", [TASK, TASK], "v1", "fake", 1, 0.004, 1)
    assert not provider[1]


def test_wrong_rendering_cannot_be_graded_as_a_valid_trial(provider, tmp_path, monkeypatch):
    replies, _, _ = provider
    replies.append(handover(NAMES[-1]))
    monkeypatch.setattr(runner, "roster_stats", lambda page: {"shown": [NAMES[-1]]})
    path = tmp_path / "live.jsonl"
    assert live.execute(path, [TASK], "v1", "fake", 1, 0.004, 1).startswith("Stopped")
    row, = read_answers(path)
    assert "rendered roster" in row["error"] and "gave_to" not in row
    assert row["hit"] == 1 and row["cost"] == 0.004
