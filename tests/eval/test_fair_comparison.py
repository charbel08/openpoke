"""Do all methods get the same question, with only the list changed?"""

import json
from html import escape

import pytest

from evals.overload import audit, curve, jobs, memory, models, padding, panels, poke
from evals.overload.models import HAIKU
from evals.overload.padding import FILLERS, pad, render
from helpers import MOMENT, hand, say, tasks_for
from server.services.execution import get_agent_roster, shortlist


def test_every_combination_has_its_own_name():
    """Without a shortlist or a check, enabling cards is identical to the original names-only control."""
    shown = {"names": (0, 0), "LRU": (10, 0), "BM25": (0, 10), "LRU+BM25": (10, 10)}
    expected = {
        name + "+check" * check + "+cards" * on: (*limits, 5 * check, on)
        for name, limits in shown.items() for check in (0, 1) for on in (0, 1)
        if name != "names" or check
    }
    assert {name: tuple(listing) for name, listing in panels.LISTS.items()} == expected and len(expected) == 14


LRU, BOTH, CHECK = "LRU", "LRU+BM25", "LRU+BM25+check"
SHORTER = [name for name, listing in panels.LISTS.items() if listing.recent or listing.matching]


def test_only_the_list_differs_from_every_name(data):
    """At each size, the short list is chosen from the same workers whose names Poke sees otherwise."""
    tasks = tasks_for(data, [*panels.A, *panels.SAME, *panels.SHORT], 2)
    checked = 0
    for key, task in tasks.items():
        q, arm, n = key.split("/")
        if arm not in panels.SHORT:
            continue
        short, every = task["input"], tasks[f"{q}/{panels.SHORT[arm][0]}/{n}"]["input"]
        assert set(short["names"]) <= set(every["names"])
        assert len(short["names"]) <= 20 if panels.SHORT[arm][1] in SHORTER else short["names"] == every["names"]
        same = ("text", "moment", "conversation", "registry")
        assert {k: short[k] for k in same} == {k: every[k] for k in same}
        checked += 1
    assert checked == 2 * len(panels.LISTS) * (2 * 5 + 2 * 2)  # tries, lists, and two questions or two drafts
    assert len(tasks["p-1/10, LRU/1"]["input"]["names"]) == 10


def test_a_list_knows_nothing_from_after_the_question(data):
    """The first draft is approved before the second one exists."""
    tasks = tasks_for(data, [f"1000, same message, {LRU}"])
    first, second = (tasks[f"p-draft-{n}/1000, same message, {LRU}/1"]["input"] for n in (1, 2))
    assert first["names"][0] == "Task 0998" and "Task 0999" not in first["names"] and "0999" not in first["conversation"]
    assert second["names"][:2] == ["Task 0999", "Task 0998"]
    assert "not shown here: 989." in first["body"] and "not shown here: 990." in second["body"]


def test_a_changed_card_needs_new_answers(data, monkeypatch):
    """The published answers to a list of every name stay valid."""

    def prints():
        return {key: t["print"] for key, t in tasks_for(data, ["1000", f"1000, {LRU}"]).items()}

    before = prints()
    monkeypatch.setattr(shortlist, "_PREVIEW", 5)
    assert {key.split("/")[1] for key, value in prints().items() if value != before[key]} == {f"1000, {LRU}"}


def _asks_a_hidden_worker(body):
    page = "".join(block["text"] for block in body["messages"][0]["content"])
    assert "First request: Write to Bob" in page and "Task 0007" not in page
    call = dict(type="tool_use", id="1", name="send_message_to_agent")
    call["input"] = {"agent_name": "Task 0007", "instructions": "Chase it"}
    return dict(stop_reason="tool_use", content=[call], usage={"input_tokens": 1, "output_tokens": 1})


def test_poke_gets_this_list_and_can_still_reach_a_hidden_worker(data, tmp_path):
    """Through OpenPoke's real loop. Naming the right worker counts, even if the list doesn't have it."""
    arm = f"1000, {LRU}"
    tasks = [tasks_for(data, [arm])[f"p-1/{arm}/1"]]
    log, ledger = tmp_path / "answers.jsonl", tmp_path / "ledger.jsonl"
    rows = jobs.run(log, tasks, poke.route, models.HAIKU, ledger, 1, 1, rehearse=_asks_a_hidden_worker)
    assert curve.table(data, rows)[arm] == {"p": {("p-1", 1): "right"}}


def _checks_first(body, choose):
    """Poke wants a new worker, sees similar ones, and then chooses."""
    name, reply = "Lamp chaser", body["messages"][-1]["content"][0]
    if reply["type"] == "tool_result":
        result = json.loads(reply["content"])["result"]
        assert result["status"] == "not_sent" and len(result["similar_agents"]) <= 5
        name = choose([card["name"] for card in result["similar_agents"]]) or name
    call = dict(type="tool_use", id="1", name="send_message_to_agent")
    call["input"] = {"agent_name": name, "instructions": "Chase it"}
    return dict(stop_reason="tool_use", content=[call], usage={"input_tokens": 1, "output_tokens": 1})


def _reuses(body):
    return _checks_first(body, lambda shown: shown[0])


def _creates(body):
    return _checks_first(body, lambda shown: None)


@pytest.mark.parametrize("answer, outcome", [(_reuses, "right"), (_creates, "duplicate")])
def test_the_choice_after_the_check_counts(data, tmp_path, answer, outcome):
    """Through OpenPoke's real loop. Without the check, the first choice counts, and that is always a duplicate here."""
    arms = [f"1000, {BOTH}", f"1000, {CHECK}"]
    tasks = [tasks_for(data, arms)[f"p-1/{arm}/1"] for arm in arms]
    log, ledger = tmp_path / "answers.jsonl", tmp_path / "ledger.jsonl"
    rows = jobs.run(log, tasks, poke.route, models.HAIKU, ledger, 1, 1, rehearse=answer)
    found = curve.table(data, rows)
    assert found[arms[0]] == {"p": {("p-1", 1): "duplicate"}} and found[arms[1]] == {"p": {("p-1", 1): outcome}}
    before, after = (rows[f"p-1/{arm}/1"] for arm in arms)
    assert "checked" not in before and after["checked"][0]["name"] == "Lamp chaser"
    assert after["checked"][0]["shown"][0] == "Task 0007"
    assert (before["used"]["calls"], after["used"]["calls"]) == (1, 2)


def page(body):
    return "".join(b["text"] for b in body["messages"][0]["content"])


def test_poke_sees_exactly_this_list_and_conversation(model):
    seen, script = model
    before = get_agent_roster().get_agents()
    script.append([say("On it."), hand('B & "C"')])
    answer = poke.route("chase it", MOMENT, "<user_message>earlier</user_message>", ["A", 'B & "C"', "D"])
    assert answer["gave_to"] == ['B & "C"'] and answer["instructions"] == ["do it"] and answer["reply"] == "On it."
    assert page(seen[0]) == (
        "<conversation_history>\n<user_message>earlier</user_message>\n</conversation_history>\n\n"
        '<active_agents>\n<agent name="A" />\n<agent name="B &amp; &quot;C&quot;" />\n<agent name="D" />\n'
        "</active_agents>\n\n<new_user_message>\nchase it\n</new_user_message>"
    )
    assert seen[0]["model"] == HAIKU and len(seen[0]["tools"]) == 4
    assert len(seen) == 1  # it stops once the work is handed over
    assert get_agent_roster().get_agents() == before


def test_an_answer_to_the_wrong_list_is_refused(model, monkeypatch):
    model[1].append([hand("A")])
    monkeypatch.setattr(type(get_agent_roster()), "get_agents", lambda self: ["A"])
    with pytest.raises(RuntimeError, match="not shown the list"):
        poke.route("chase it", MOMENT, "", ["A", "B"])


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setattr(models, "count", lambda model, text: len(text) // 4)
    workers = [f"Job {i:04}" for i in range(1000)]
    owner = workers[500] = 'Lee & "Co"'
    history = f"Earlier {escape(owner)}. [SUCCESS] {escape(escape(owner))}: Done. {owner} replied."
    person = {"today": "2027-09-21T13:18", "workers": workers, "conversation": history}
    q = {
        "id": "user-42",
        "kind": "follow-up",
        "text": "ok send that",
        "right": [owner],
        "similar": workers[10:110],
    }
    pages = panels.pages({**person, "questions": [q]})
    person["filler"] = {f: padding.measure(workers, pages, f, HAIKU) for f in FILLERS}
    return person, q


@pytest.mark.parametrize("kind", ["follow-up", "new"])
def test_nested_sweep_preserves_chronology_and_owner(case, kind):
    person, q = case
    if kind == "new":
        q = {**q, "kind": "new", "right": []}
    assert panels.names(person, q, "30", 1) != panels.names(person, q, "30", 2)
    for attempt in (1, 2, 3):
        previous = []
        for size in panels.SIZES:
            listed = panels.panel(person, q, str(size), attempt)["names"]
            assert len(listed) == size and set(q["right"]) <= set(listed)
            keep = set(previous)
            assert [name for name in listed if name in keep] == previous
            previous = listed
        assert previous == person["workers"]


NAMES = [f"Person {n} Query" for n in range(1000)]
NAMES[30], NAMES[500] = 'Mixed "quotes" & symbols', "Owner <A&B>"


def _tokens(model, text):
    """A name takes more tokens than a plain word, and a very long name takes far more."""
    return sum(len(line) // 3 if line.startswith("<agent") else len(line.split()) for line in text.splitlines())


@pytest.mark.parametrize("filler", FILLERS)
def test_every_page_is_as_long_as_the_full_list(monkeypatch, filler):
    """One measurement for everybody isn't enough, because each page keeps other names."""
    monkeypatch.setattr(models, "count", _tokens)
    names = [*NAMES[:990], *(f"Person {n} " + "Query " * 100 for n in range(990, 1000))]
    pages = {"short names": names[:10], "long names": names[-10:]}
    found = padding.measure(names, pages, filler, HAIKU)
    goal = found["list_tokens"]
    assert goal == _tokens(HAIKU, render(names)) and found["pages"]["short names"]["ratio"] > 1
    for page, kept in pages.items():
        saved = found["pages"][page]
        body = pad(names, kept, filler, saved["ratio"])
        assert saved["tokens"] == _tokens(HAIKU, body) and saved["print"] == jobs.fingerprint(body)
        assert padding.gap(found, page) == abs(saved["tokens"] / goal - 1) <= padding.CLOSE
    wrong = pad(names, pages["long names"], filler, found["pages"]["short names"]["ratio"])
    assert abs(_tokens(HAIKU, wrong) / goal - 1) > padding.CLOSE


def _said(who, at, text):
    return f'<{who} timestamp="2027-09-{at}:00">{text}</{who}>\n'


@pytest.fixture
def recent_chat():
    workers = [f"Job {i:04}" for i in range(996)] + ["Bell &amp; Co Boiler", "Roof Quote", "Cake Order", "Dentist"]
    workers[996] = "Bell & Co Boiler"
    chat = (
        "<conversation_summary>Earlier things.</conversation_summary>\n"
        + _said("user_message", "10 09:00", "Get the boiler fixed")
        + _said("agent_message", "10 09:02", "[SUCCESS] Bell &amp;amp; Co Boiler: To: Bell\nSubject: boiler")
        + _said("poke_reply", "10 09:02", "Shall I send it?")
        + _said("user_message", "10 09:04", "Yes, send it")
        + _said("agent_message", "10 09:06", "[SUCCESS] Bell &amp;amp; Co Boiler: Sent.")
        + _said("user_message", "11 10:00", "Price for a new roof?")
        + _said("agent_message", "11 10:02", "[SUCCESS] Roof Quote: To: Roofers\nSubject: price")
        + _said("poke_reply", "11 10:02", "Here is the draft")
        + _said("user_message", "12 10:00", "Order a cake")
        + _said("agent_message", "12 10:02", "[SUCCESS] Cake Order: Ordered.")
    ).rstrip("\n")
    q = dict(id="p-1", kind="follow-up", hint="thing", text="any news on the boiler", similar=workers[:5])
    person = dict(
        person="p",
        today="2027-09-12T12:00",
        workers=workers,
        conversation=chat,
        questions=[{**q, "right": [workers[996]]}],
        requests={w: [["2026-01-01T00:00", "hello"]] for w in workers},
    )
    person["requests"][workers[996]] = [["2027-09-10T09:00", "fix it"], ["2027-09-10T09:04", "send it"]]
    return person, person["questions"][0]


def test_the_four_cells_change_one_thing_each_and_the_right_worker_moves(recent_chat):
    person, q = recent_chat
    right = q["right"][0]
    for size, arms in panels.MIXED.items():
        places = []
        for n in (1, 2, 3):
            both, chat, listed, neither = [panels.panel(person, q, arm, n) for arm in arms]
            assert both["names"] == listed["names"] and chat["names"] == neither["names"]
            assert both["conversation"] == chat["conversation"] == person["conversation"]
            assert listed["conversation"] == neither["conversation"] == memory.without(person, right)
            assert set(both["names"]) == set(panels.names(person, q, size, n))
            assert right not in chat["names"] and not set(chat["names"]) - set(person["workers"])
            assert not (set(chat["names"]) - set(both["names"])) & set(q["similar"])  # the stand-in is unlike it
            assert len(both["names"]) == int(size) and len(chat["names"]) == (10 if size == "10" else 999)
            assert both["names"] != sorted(both["names"], key=person["workers"].index)  # no longer by age
            places.append(both["names"].index(right) * 3 // int(size))
            variants = {arm: panels.panel(person, q, arm, n) for a in panels.MIXED.values() for arm in a}
            variants |= {s: panels.panel(person, q, s, n) for s in panels.MIXED}
            audit._check_memory(person, q, n, variants)
            variants[arms[2]] = {**variants[arms[2]], "conversation": person["conversation"]}
            with pytest.raises(ValueError, match="more than the task"):
                audit._check_memory(person, q, n, variants)
        assert places == [0, 1, 2]
