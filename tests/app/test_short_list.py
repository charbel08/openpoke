"""Does Poke see the right short list of workers?"""

import asyncio
import re
from unittest.mock import AsyncMock, Mock

import pytest

from evals.overload import ranking
from server.agents.interaction_agent import tools
from server.agents.interaction_agent.agent import prepare_message_with_history
from server.config import get_settings
from server.services.execution import get_agent_roster
from server.services.execution.shortlist import _bm25, shortlist_agents


def page(recent, monkeypatch, matching=0, message="hello"):
    monkeypatch.setattr(get_settings(), "recent_agents_limit", recent)
    monkeypatch.setattr(get_settings(), "matching_agents_limit", matching)
    text = prepare_message_with_history(message, "")[0]["content"]
    return text.partition("<active_agents>\n")[2].partition("\n</active_agents>")[0]


def shown(text):
    return re.findall(r'<agent name="([^"]*)"', text)


def test_off_lists_every_name_as_before(work, monkeypatch):
    assert page(0, monkeypatch) == page(10, monkeypatch) == "None"
    for name in ("B", "A"):
        work(name, "2027-01-01 09:00:00", request="Do it")
    assert page(0, monkeypatch) == '<agent name="B" />\n<agent name="A" />'


def test_shows_the_latest_ones_and_says_how_many_are_left_out(work, monkeypatch):
    for day in range(1, 13):
        work(f"Task {day}", f"2027-01-{day:02} 09:00:00", request="Do it")
    work("Task 1", "2027-02-01 09:00:00", request="Do it again")
    text = page(3, monkeypatch)
    assert shown(text) == ["Task 1", "Task 12", "Task 11"]
    assert "Other agents, not shown here: 9." in text
    assert "not shown" not in page(12, monkeypatch)


def test_a_reminder_counts_as_use(work):
    """A reminder starts an agent without a request, and the user may answer it."""
    work("Dentist", "2026-01-05 09:00:00", request="Remind me every January")
    work("Flights", "2026-12-01 09:00:00", request="Find flights", result="Found two")
    work("Dentist", "2027-01-05 09:00:00", result="Time to book the dentist")
    assert [card.name for card in shortlist_agents(["Dentist", "Flights"], "", 1, 0)] == ["Dentist"]


def test_adds_an_old_agent_that_matches_the_message(work, monkeypatch):
    """Found by what it was told, not only by its name. An agent that is also recent is shown once."""
    work("Ellery Home Order Chase", "2026-01-01 09:00:00", request="Chase the shop about the late floor lamp")
    work("Ellery Home Lamp Return", "2026-01-02 09:00:00", request="Return the desk lamp")
    work("Boiler", "2026-01-03 09:00:00", request="Book a boiler service")
    work("Museum Lamp Invoice", "2027-01-01 09:00:00", request="Pay the lamp invoice")
    message = "On my late floor lamp order, can it go to the museum?"
    assert shown(page(1, monkeypatch, 0, message)) == ["Museum Lamp Invoice"]
    assert shown(page(1, monkeypatch, 2, message)) == ["Museum Lamp Invoice", "Ellery Home Order Chase"]
    assert shown(page(1, monkeypatch, 10, message)) == [
        "Museum Lamp Invoice",
        "Ellery Home Order Chase",
        "Ellery Home Lamp Return",
    ]


def test_a_message_without_a_match_shows_only_the_recent_ones(work, monkeypatch):
    work("Boiler", "2026-01-01 09:00:00", request="Book a boiler service")
    work("Flights", "2027-01-01 09:00:00", request="Find flights")
    for message in ("Yes, send it", "👍", ""):
        assert shown(page(1, monkeypatch, 10, message)) == ["Flights"]


def test_finds_words_in_any_alphabet(work, monkeypatch):
    work("Zoë's Café", "2026-01-01 09:00:00", request="Réserver une table")
    work("Müller", "2026-01-02 09:00:00", request="حجز طاولة")
    work("Flights", "2027-01-01 09:00:00", request="Find flights")
    assert shown(page(1, monkeypatch, 1, "RÉSERVER encore ?")) == ["Flights", "Zoë&#x27;s Café"]
    assert shown(page(1, monkeypatch, 1, "طاولة")) == ["Flights", "Müller"]


def test_ranks_like_the_search_that_was_measured():
    """The benchmark's own BM25 found the right worker for 92% of old tasks. On plain English both give the same scores."""
    told = {f"Agent {n}": f"order {'lamp ' * (n % 3)}for room {n} from shop {n % 4}" for n in range(12)}
    message = "Is the lamp for room 7 from shop 3 late?"
    measured = ranking.scores("bm25", message, {name: [("", text)] for name, text in told.items()})
    ours = _bm25(message, {name: f"{name} {text}" for name, text in told.items()})
    assert ours == pytest.approx({name: score for name, score in measured.items() if score})


def test_a_hidden_agent_is_reached_by_its_exact_name(work, monkeypatch):
    work("Old", "2026-01-01 09:00:00", request="Do it")
    work("New", "2027-01-01 09:00:00", request="Do it")
    assert shown(page(1, monkeypatch)) == ["New"]
    monkeypatch.setattr(tools, "_EXECUTION_BATCH_MANAGER", Mock(execute_agent=AsyncMock()))

    async def send():
        return tools.send_message_to_agent("Old", "Carry on")

    assert asyncio.run(send()).payload["new_agent_created"] is False
    assert get_agent_roster().get_agents() == ["Old", "New"]
