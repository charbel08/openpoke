"""Checks on the eval itself, so its scores can be trusted. No AI calls."""

import re

import pytest

from evals import shown
from evals.cases import SavedChat
from server.agents.interaction_agent import agent
from server.services.execution import get_agent_roster, get_execution_agent_logs


@pytest.fixture
def chat(tmp_path):
    roster, logs = get_agent_roster(), get_execution_agent_logs()
    real = roster._roster_path, logs._base_dir
    yield SavedChat(tmp_path)
    roster._roster_path, logs._base_dir = real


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
        few, more, everyone = (chat._choose(message, size, 1) for size in (10, 50, "all"))
        assert set(message.right) <= set(few) <= set(more) <= set(everyone)
        assert len(few) >= 10 and len(more) == 50
        assert few == [w for w in chat.workers if w in few]  # oldest first, as OpenPoke lists them
        assert {w for w in everyone if message.topic in chat._topics[w]} == set(message.right)


def test_the_same_try_always_gives_the_same_list(chat):
    message = chat.messages[50]
    assert chat._choose(message, 10, 1) == chat._choose(message, 10, 1) != chat._choose(message, 10, 2)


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
