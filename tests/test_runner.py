"""Offline replay and budget regression tests. Never contact a provider."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from decimal import Decimal
from pathlib import Path
from threading import Event

import httpx
import pytest

from evals import run
from server.agents.interaction_agent import tools
from server.config import get_settings
from server.logging_config import logger
from server.openrouter_client import request_chat_completion
from server.services.conversation import get_conversation_log, get_working_memory_log
from server.services.execution import get_agent_roster, get_execution_agent_logs


@pytest.fixture
def replay(tmp_path, monkeypatch):
    responses, stop = [], Event()

    async def post(self, url, **kwargs):
        reply = responses.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, body = reply if isinstance(reply, tuple) else (200, reply)
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    settings = get_settings()
    for obj, attr in ((get_agent_roster(), "_roster_path"), (get_execution_agent_logs(), "_base_dir"),
                      (get_conversation_log(), "_path"), (get_working_memory_log(), "_path"),
                      (httpx, "AsyncClient"), (tools, "_EXECUTION_BATCH_MANAGER"), (logger, "level"),
                      (run._Meter, "stop_event"), *((settings, key) for key in type(settings).model_fields)):
        monkeypatch.setattr(obj, attr, getattr(obj, attr))
    settings.openrouter_api_key = "fake"
    run.start(str(tmp_path), "fake", stop)
    return responses, stop


def response(cost=0.004, more=False):
    message = {"content": "Done"}
    if more:
        message["tool_calls"] = [{"id": "1", "function": {
            "name": "send_message_to_user", "arguments": {"message": "On it"}}}]
    return {"choices": [{"message": message}], "usage": {"cost": cost, "prompt_tokens": 25}}


def test_partial_budget_blocks_second_call_and_charges_first_before_retry(replay, tmp_path):
    responses, stop = replay
    responses.extend([response(more=True), response()])
    path = tmp_path / "answers.jsonl"
    todo = [("v206", "chronological", 1)]
    with ThreadPoolExecutor(1) as pool:
        status = run.run(pool, 1, todo, 0.005, path, "version", 0.004)
        assert status.startswith("Stopped") and len(responses) == 1 and not stop.is_set()
        assert run.run(pool, 1, todo, 0.008, path, "version", 0.004) == "Finished."
    first, second = run.read_answers(path)
    assert "spending limit" in first["error"] and "gave_to" not in first
    assert first["cost"] == second["cost"] == 0.004 and second["gave_to"] == []


TODO = [(message, "chronological", 1) for message in ("v206", "v174", "v013", "v115", "v162")]


@pytest.mark.parametrize("failure", [
    response(None),
    httpx.ReadTimeout("provider timed out"),
    (429, {"error": {"message": "rate limited"}}),
    (502, {"error": {"message": "provider down"}}),
])
def test_a_failed_call_costs_one_try_and_not_the_run(replay, tmp_path, failure):
    responses, stop = replay
    responses.extend([response(), failure, response(), failure, response()])
    path = tmp_path / "answers.jsonl"
    with ThreadPoolExecutor(1) as pool:
        assert "Failed tries: 2" in run.run(pool, 1, TODO, 1, path, "version", 0.004)
        assert not responses and not stop.is_set()
        responses.extend([response(), response()])  # only the two failed tries are asked again
        assert run.run(pool, 1, TODO, 1, path, "version", 0.004) == "Finished."
    answered = [r["message"] for r in run.read_answers(path) if "gave_to" in r]
    assert not responses and sorted(answered) == sorted(message for message, _, _ in TODO)


def test_an_unknown_charge_counts_as_the_most_it_could_be(replay, tmp_path):
    responses, _ = replay
    responses.extend([response(more=True), httpx.ReadTimeout("provider timed out"), response()])
    path = tmp_path / "answers.jsonl"
    with ThreadPoolExecutor(1) as pool:
        run.run(pool, 1, TODO, 0.011, path, "version", 0.004)
        row, = run.read_answers(path)
        assert (row["cost"], row["unknown_cost"]) == (0.004, 0.004) and "error" in row and "gave_to" not in row
        # $0.008 may be gone, so another $0.004 call could pass the $0.011 cap.
        assert run.run(pool, 1, TODO, 0.011, path, "version", 0.004).startswith("Stopped early")
    assert len(responses) == 1


@pytest.mark.parametrize("allowance, calls_left", [("0.007", 1), ("0.008", 0)])
def test_a_failed_side_call_spoils_the_try_and_uses_its_allowance(replay, monkeypatch, allowance, calls_left):
    responses, _ = replay
    responses.extend([(429, {}), response()])
    execute = run._Poke.execute

    async def with_side_call(self, text):
        with suppress(Exception):  # as a change to OpenPoke might do
            await request_chat_completion(model="m", messages=[])
        return await execute(self, text)

    monkeypatch.setattr(run._Poke, "execute", with_side_call)
    row = run.play("v206", "chronological", 1, Decimal(allowance), Decimal("0.004"))
    assert "error" in row and "gave_to" not in row and len(responses) == calls_left


def test_a_call_above_the_bound_stops_the_run_until_the_bound_is_raised(replay, tmp_path):
    responses, stop = replay
    responses.extend([response(0.009), response()])
    path = tmp_path / "answers.jsonl"
    with ThreadPoolExecutor(1) as pool:
        assert "higher --max-call-cost" in run.run(pool, 1, TODO[:1], 1, path, "version", 0.004)
        assert stop.is_set()
        stop.clear()  # a new process would not remember it, but the file does
        assert "higher --max-call-cost" in run.run(pool, 1, TODO[:1], 1, path, "version", 0.004)
        assert len(responses) == 1
        assert run.run(pool, 1, TODO[:1], 1, path, "version", 0.01) == "Finished."


def test_replay_records_clock_and_usage_across_calls(replay):
    responses, _ = replay
    responses.extend([response(more=True), response()])
    m = run._chat.messages_for("followups")[0]
    row = run.play(m.id, "followups", 1, Decimal("0.1"), Decimal("0.01"))
    assert row["calls"] == 2 and row["prompt_tokens"] == 50 and row["latency_ms"] >= 0
    assert next(get_conversation_log().iter_entries()) == ("user_message", m.at, m.text)


def test_plan_keeps_followups_separate(replay):
    chat = run._chat
    todo = run.plan(chat, list(run.SIZES))
    for size in run.SIZES:
        assert {mid for mid, condition, _ in todo if condition == size} == {m.id for m in chat.messages_for(size)}
    assert len(todo) == len(set(todo))


def test_resume_checks_code_data_and_config(monkeypatch):
    original = run.version_of("model", k=5)
    assert original != run.version_of("model", k=10)
    assert original != run.version_of("another-model", k=5)
    read = Path.read_bytes
    for target in (run.DATA / "messages.json", Path(run.__file__)):
        monkeypatch.setattr(Path, "read_bytes", lambda p: b"changed" if p == target else read(p))
        assert run.version_of("model", k=5) != original


def test_interrupted_run_cannot_silently_repeat_charges(tmp_path, monkeypatch):
    def crash(*args):
        raise RuntimeError("worker lost")

    monkeypatch.setattr(run, "play", crash)
    with ThreadPoolExecutor(1) as pool:
        args = (pool, 1, [("v206", "chronological", 1)], 1, tmp_path / "run.jsonl", "v", 0.01)
        with pytest.raises(RuntimeError, match="worker lost"):
            run.run(*args)
        with pytest.raises(SystemExit, match="interrupted"):
            run.run(*args)


@pytest.mark.parametrize("bound", [0, -0.1, float("nan"), float("inf")])
def test_no_dispatch_without_a_finite_positive_bound(bound, tmp_path):
    with ThreadPoolExecutor(1) as pool, pytest.raises(SystemExit, match="finite positive"):
        run.run(pool, 1, [], 1, tmp_path / "run.jsonl", "v", bound)
