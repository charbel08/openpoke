"""Checks on the eval itself, so its scores can be trusted. No AI calls."""

import asyncio
import json
import re
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from evals import run, score, shown
from evals.cases import DATA, SavedChat
from server.agents.interaction_agent import agent, tools
from server.config import get_settings
from server.logging_config import logger
from server.openrouter_client import request_chat_completion
from server.services.conversation import get_conversation_log, get_working_memory_log
from server.services.execution import get_agent_roster, get_execution_agent_logs


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """The saved chat. OpenPoke's own file locations are put back afterwards."""

    for owner, name in ((get_agent_roster(), "_roster_path"), (get_execution_agent_logs(), "_base_dir"),
                        (get_conversation_log(), "_path"), (get_working_memory_log(), "_path")):
        monkeypatch.setattr(owner, name, getattr(owner, name))
    return SavedChat(tmp_path)


def returning(chat):
    return [m for m in chat.messages if m.right]


def test_the_data_is_complete(chat):
    assert (len(chat.messages), len(returning(chat)), len(chat.workers)) == (138, 108, 151)
    for message in chat.messages:
        assert set(message.right) <= set(chat.workers)
        for worker in message.right:
            assert message.topic in chat._topics[worker]


def test_worker_files_stay_out_of_the_real_data_folder(chat, tmp_path):
    names = chat.set_up(chat.messages[0], 10, 1)
    assert get_agent_roster().get_agents() == names
    assert len(list(tmp_path.glob("*.log"))) == len(names)


def test_lists_have_the_right_workers_and_no_second_answer(chat):
    for message in chat.messages:
        few, more, everyone = (chat.workers_for(message, size, 1) for size in (10, 50, "all"))
        assert set(message.right) <= set(few) <= set(more) <= set(everyone)
        assert len(few) >= 10 and len(more) == 50
        assert few == [w for w in chat.workers if w in few]  # oldest first, as OpenPoke lists them
        assert {w for w in everyone if message.topic in chat._topics[w]} == set(message.right)


def test_the_same_try_always_gives_the_same_list(chat):
    message = chat.messages[50]
    assert chat.workers_for(message, 10, 1) == chat.workers_for(message, 10, 1) != chat.workers_for(message, 10, 2)


def test_histories_never_give_away_the_future(chat):
    logs = get_execution_agent_logs()
    for message in chat.messages[::10]:
        for worker in chat.set_up(message, "all", 1):
            entries = list(logs.iter_entries(worker))
            assert entries, "an empty history would show that the worker is only there to fill the list"
            assert all(stamp < message.at for _, stamp, _ in entries)


def test_the_right_worker_had_already_been_given_work(chat):
    logs = get_execution_agent_logs()
    for message in returning(chat):
        chat.set_up(message, 10, 1)
        for worker in message.right:
            tag, stamp, _ = next(logs.iter_entries(worker))
            assert tag == "agent_request" and stamp >= chat.messages[0].at


def test_the_page_shows_the_message_and_every_listed_worker(chat):
    message = returning(chat)[0]
    names = chat.set_up(message, 50, 1)
    page = chat.page(message)
    assert message.text in page and message.conversation in page
    assert shown.workers_shown(page) == names


def test_a_right_worker_left_off_the_page_is_reported(chat, monkeypatch):
    message = returning(chat)[0]
    chat.messages = [message]
    kept = agent._render_active_agents
    monkeypatch.setattr(agent, "_render_active_agents", lambda: re.sub(f'<agent name="{message.right[0]}" />', "", kept()))
    report = shown.report(chat)
    assert "0 of 3 (0%)" in report and f"Not shown: {message.id}, 10 workers, 3x" in report


def test_names_with_symbols_are_recognised():
    assert shown.workers_shown('<agent name="Sugar &amp; Slate Cake" last_used="today" />') == ["Sugar & Slate Cake"]


# -- Marking --


@pytest.mark.parametrize("gave_to, expected", [
    (["Roof Claim"], score.RIGHT),
    (["Roof Cover"], score.RIGHT),
    (["Roof Claim", "Roof Cover"], score.RIGHT),
    (["Roof claim"], score.DUPLICATE),  # OpenPoke compares names letter for letter
    (["Dentist"], score.WRONG),
    (["Dentist", "Roof claim"], score.WRONG),
    (["Roof Claim", "Dentist"], score.EXTRA),
    ([], score.NOBODY),
])
def test_marks_for_a_topic_robin_comes_back_to(chat, gave_to, expected):
    message = a_message(chat, right=("Roof Claim", "Roof Cover"))
    assert score.mark(message, ["Roof Claim", "Roof Cover", "Dentist"], gave_to) == expected


@pytest.mark.parametrize("gave_to, expected", [
    (["Piano"], score.RIGHT), (["Dentist"], score.WRONG), (["Piano", "Dentist"], score.EXTRA), ([], score.NOBODY),
])
def test_marks_for_a_new_topic(chat, gave_to, expected):
    assert score.mark(a_message(chat, right=()), ["Dentist"], gave_to) == expected


def a_message(chat, right):
    return type(chat.messages[0])("v0", "", "", "", right, "")


def test_the_saved_answers_keep_their_marks(chat):
    marks = score.mark_all(chat, json.loads((DATA / "baseline.json").read_text()))
    back = {m.id for m in returning(chat)}
    misplaced = [sum(m in score.MISPLACED for m in score.at(marks, size, back).values()) for size in (10, 50, "all")]
    assert misplaced == [18, 39, 59]


def test_a_comparison_points_the_right_way(chat):
    keys = [(m.id, "all", 1) for m in returning(chat)]
    before = dict.fromkeys(keys, score.DUPLICATE)
    after = {**before, **dict.fromkeys(keys[:54], score.RIGHT)}
    assert score.compare(chat, before, after, score.MISPLACED).startswith("-50 points")
    assert "up on 54 messages, down on 0, same on 54" in score.compare(chat, before, after, (score.RIGHT,))


# -- The paid run, with a stand-in AI --


@pytest.fixture
def ask(chat, tmp_path, monkeypatch):
    """Runs one try. The stand-in gives these answers in order, and a call too many fails the test."""

    settings, answers, asked = get_settings(), [], []

    async def post(self, url, json, **_):
        asked.append(json)
        answer = answers.pop(0)
        body = answer if "choices" in answer else {"choices": [{"message": answer}], "usage": {"cost": 0.004}}
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    for owner, name in ((httpx, "AsyncClient"), (tools, "_EXECUTION_BATCH_MANAGER"), (logger, "level"),
                        *((settings, field) for field in type(settings).model_fields)):
        monkeypatch.setattr(owner, name, getattr(owner, name))
    settings.openrouter_api_key = "stand-in"
    settings.conversation_summary_threshold = 1  # the first reply would set off a summary
    settings.conversation_summary_tail_size = 0
    run.start(str(tmp_path), "some/model")

    def one(*given, allowance=1.0):
        answers[:], asked[:] = given, []
        return run.play(returning(run._chat)[0].id, "all", 1, allowance), asked

    return one


def call(name, **arguments):
    return {"id": "1", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


REPLY = {"content": "", "tool_calls": [call("send_message_to_user", message="On it")]}
HANDOVER = {"content": "", "tool_calls": [call("send_message_to_agent", agent_name="Roof", instructions="Chase it")]}


def test_poke_is_stopped_once_it_hands_over_the_work(ask):
    row, asked = ask(HANDOVER)
    assert (row["gave_to"], row["instructions"], row["calls"], row["cost"]) == (["Roof"], ["Chase it"], 1, 0.004)
    assert asked[0]["model"] == "some/model" and "Roof" in get_agent_roster().get_agents()
    message, page = returning(run._chat)[0], asked[0]["messages"][1]["content"]
    assert message.conversation in page and message.text in page and len(shown.workers_shown(page)) == 151


def test_a_reply_to_robin_comes_first_and_starts_no_summary(ask):
    row, asked = ask(REPLY, HANDOVER)
    assert row["gave_to"] == ["Roof"] and len(asked) == 2 and row["cost"] == 0.008


def test_answering_without_a_worker_is_an_answer(ask):
    row, _ = ask({"content": "It is on Saturday"})
    assert row["gave_to"] == [] and row["reply"] == "It is on Saturday"


@pytest.mark.parametrize("broken", [
    {"choices": [{"message": {"content": ""}, "finish_reason": "error"}], "usage": {"cost": 0.004}},
    {"choices": [{"message": HANDOVER}]},  # no cost given
])
def test_a_failed_call_is_not_counted_as_pokes_choice(ask, broken):
    row, _ = ask(broken)
    assert "error" in row and "gave_to" not in row


def test_calls_from_any_part_of_openpoke_count_towards_the_limit(ask):
    ask(HANDOVER)
    with pytest.raises(IndexError):  # the stand-in has no answers left, so the call did reach it
        asyncio.run(request_chat_completion(model="m", messages=[]))
    assert run._Meter.calls == 2
    row, asked = ask(REPLY, REPLY, HANDOVER, allowance=0.005)
    assert "spending limit" in row["error"] and len(asked) == 2


def spend(made):
    """Stands in for `play`: each try makes this many calls at $0.004, and None fails."""

    def play(message, size, attempt, allowance):
        calls = made.pop(0)
        row = {"message": message, "listed": size, "try": attempt, "calls": calls or 1, "cost": 0.004 * (calls or 0)}
        return {**row, "error": "broken"} if calls is None else {**row, "gave_to": []}

    return play


def test_a_run_stays_under_its_cap_and_continues_later(chat, tmp_path, monkeypatch):
    todo, path = run.plan(chat, ["all"]), tmp_path / "answers.jsonl"
    assert len(todo) == 354
    monkeypatch.setattr(run, "play", spend([1] + [8] * 400))
    with ThreadPoolExecutor(1) as pool:
        assert run.run(pool, 8, todo, 0.5, path, "a").startswith("Stopped early")
        assert 0.4 < sum(r["cost"] for r in score.read_answers(path)) <= 0.5
        assert run.run(pool, 8, todo, 20, path, "a") == "Finished."
        with pytest.raises(SystemExit):
            run.run(pool, 8, todo, 20, path, "b")
    rows = score.read_answers(path)
    assert sorted((r["message"], r["try"]) for r in rows) == sorted((m, t) for m, _, t in todo)


def test_a_first_failure_stops_the_run_and_is_tried_again_later(chat, tmp_path, monkeypatch):
    todo, path = run.plan(chat, ["all"])[:3], tmp_path / "answers.jsonl"
    monkeypatch.setattr(run, "play", spend([None, 1, None, 1, 1]))
    with ThreadPoolExecutor(1) as pool:
        assert "Failed tries: 1" in run.run(pool, 8, todo, 1, path, "a") and len(score.read_answers(path)) == 1
        assert run.run(pool, 8, todo, 1, path, "a").startswith("Finished. Failed tries: 1.")
        assert run.run(pool, 8, todo, 1, path, "a") == "Finished."
    assert {(r["message"], r["listed"], r["try"]) for r in score.read_answers(path) if "gave_to" in r} == set(todo)
