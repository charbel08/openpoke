"""The spending cap, retries and resuming. Never contact a provider."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, suppress
from decimal import Decimal
from functools import partial
from threading import Event

import httpx
import pytest

from evals.overload import runner
from evals.overload.generator import NOW
from server.agents.interaction_agent import tools
from server.config import get_settings
from server.logging_config import logger
from server.openrouter_client import request_chat_completion
from server.services.conversation import get_conversation_log, get_working_memory_log
from server.services.execution import get_agent_roster, get_execution_agent_logs

TODO = [(case, "reference/5/full", 1) for case in ("bakery", "choir", "housing", "pottery", "cycle")]


def play(key, allowance, bound):
    runner._Meter.reset(allowance, bound)
    message, listed, attempt = key
    row = runner.route("Any news?", "Earlier history", NOW, nullcontext())
    return {"message": message, "listed": listed, "try": attempt, **row}


def run(pool, todo, cap, path, bound=0.004, job=play):
    return runner.run(pool, 1, todo, cap, path, "version", bound, lambda key: partial(job, key))


@pytest.fixture
def provider(tmp_path, monkeypatch):
    responses, stop = [], Event()

    async def post(self, url, **kwargs):
        reply = responses.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, body = reply if isinstance(reply, tuple) else (200, reply)
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    settings = get_settings()
    for obj, attr in ((httpx, "AsyncClient"), (tools, "_EXECUTION_BATCH_MANAGER"), (logger, "level"),
                      (runner._Meter, "stop_event"), *((settings, key) for key in type(settings).model_fields)):
        monkeypatch.setattr(obj, attr, getattr(obj, attr))
    for obj, attr, name in ((get_agent_roster(), "_roster_path", "roster.json"),
                            (get_execution_agent_logs(), "_base_dir", ""),
                            (get_conversation_log(), "_path", "chat.txt"),
                            (get_working_memory_log(), "_path", "memory.txt")):
        monkeypatch.setattr(obj, attr, tmp_path / name)
    settings.openrouter_api_key = "fake"
    runner.configure("fake", stop)
    return responses, stop


def response(cost=0.004, more=False):
    message = {"content": "Done"}
    if more:
        message["tool_calls"] = [{"id": "1", "function": {
            "name": "send_message_to_user", "arguments": {"message": "On it"}}}]
    return {"choices": [{"message": message}], "usage": {"cost": cost, "prompt_tokens": 25}}


def test_partial_budget_blocks_second_call_and_charges_first_before_retry(provider, tmp_path):
    responses, stop = provider
    responses.extend([response(more=True), response(), response()])
    path = tmp_path / "trials.jsonl"
    with ThreadPoolExecutor(1) as pool:
        assert run(pool, TODO[:1], 0.005, path).startswith("Stopped")
        assert len(responses) == 2 and not stop.is_set()
        assert run(pool, TODO[:1], 0.008, path) == "Finished."
    first, second = runner.read_answers(path)
    assert "spending limit" in first["error"] and "gave_to" not in first
    assert first["cost"] == second["cost"] == 0.004 and second["gave_to"] == []


@pytest.mark.parametrize("failure", [
    response(None),
    httpx.ReadTimeout("provider timed out"),
    (429, {"error": {"message": "rate limited"}}),
    (502, {"error": {"message": "provider down"}}),
])
def test_a_failed_call_costs_one_try_and_not_the_run(provider, tmp_path, failure):
    responses, stop = provider
    responses.extend([response(), failure, response(), failure, response()])
    path = tmp_path / "trials.jsonl"
    with ThreadPoolExecutor(1) as pool:
        assert "Failed tries: 2" in run(pool, TODO, 1, path)
        assert not responses and not stop.is_set()
        responses.extend([response(), response()])  # only the two failed tries are asked again
        assert run(pool, TODO, 1, path) == "Finished."
    answered = [r["message"] for r in runner.read_answers(path) if "gave_to" in r]
    assert not responses and sorted(answered) == sorted(message for message, _, _ in TODO)


def test_an_unknown_charge_counts_as_the_most_it_could_be(provider, tmp_path):
    responses, _ = provider
    responses.extend([response(more=True), httpx.ReadTimeout("provider timed out"), response()])
    path = tmp_path / "trials.jsonl"
    with ThreadPoolExecutor(1) as pool:
        run(pool, TODO, 0.011, path)
        row, = runner.read_answers(path)
        assert (row["cost"], row["unknown_cost"]) == (0.004, 0.004) and "error" in row and "gave_to" not in row
        # $0.008 may be gone, so another $0.004 call could pass the $0.011 cap.
        assert run(pool, TODO, 0.011, path).startswith("Stopped early")
    assert len(responses) == 1


@pytest.mark.parametrize("allowance, calls_left", [("0.007", 1), ("0.008", 0)])
def test_a_failed_side_call_spoils_the_try_and_uses_its_allowance(provider, monkeypatch, allowance, calls_left):
    responses, _ = provider
    responses.extend([(429, {}), response()])
    execute = runner._Poke.execute

    async def with_side_call(self, text):
        with suppress(Exception):  # as a change to OpenPoke might do
            await request_chat_completion(model="m", messages=[])
        return await execute(self, text)

    monkeypatch.setattr(runner._Poke, "execute", with_side_call)
    row = play(TODO[0], Decimal(allowance), Decimal("0.004"))
    assert "error" in row and "gave_to" not in row and len(responses) == calls_left


def test_a_call_above_the_bound_stops_the_run_until_the_bound_is_raised(provider, tmp_path):
    responses, stop = provider
    responses.extend([response(0.009), response()])
    path = tmp_path / "trials.jsonl"
    with ThreadPoolExecutor(1) as pool:
        assert "higher --max-call-cost" in run(pool, TODO[:1], 1, path)
        assert stop.is_set()
        stop.clear()  # a new process would not remember it, but the file does
        assert "higher --max-call-cost" in run(pool, TODO[:1], 1, path)
        assert len(responses) == 1
        assert run(pool, TODO[:1], 1, path, bound=0.01) == "Finished."


def test_a_try_records_the_frozen_clock_and_usage_across_calls(provider):
    responses, _ = provider
    responses.extend([response(more=True), response()])
    row = play(TODO[0], Decimal("0.1"), Decimal("0.01"))
    assert row["calls"] == 2 and row["prompt_tokens"] == 50 and row["latency_ms"] >= 0
    assert next(get_conversation_log().iter_entries()) == ("user_message", NOW, "Any news?")


def test_interrupted_run_cannot_silently_repeat_charges(tmp_path):
    def crash(*args):
        raise RuntimeError("worker lost")

    path = tmp_path / "trials.jsonl"
    with ThreadPoolExecutor(1) as pool:
        with pytest.raises(RuntimeError, match="worker lost"):
            run(pool, TODO[:1], 1, path, job=crash)
        with pytest.raises(SystemExit, match="interrupted"):
            run(pool, TODO[:1], 1, path, job=crash)


@pytest.mark.parametrize("bound", [0, -0.1, float("nan"), float("inf")])
def test_no_dispatch_without_a_finite_positive_bound(bound, tmp_path):
    with ThreadPoolExecutor(1) as pool, pytest.raises(SystemExit, match="finite positive"):
        run(pool, [], 1, tmp_path / "trials.jsonl", bound=bound)
