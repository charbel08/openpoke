"""The controlled memory experiment: what changes between its cells, and whether it can tell known habits apart."""

import json
from pathlib import Path

import pytest

from evals.overload import audit, curve, memory, models, panels, plan, rules

PEOPLE = Path(curve.__file__).parent / "people"


def _said(who, at, text):
    return f'<{who} timestamp="2027-09-{at}:00">{text}</{who}>\n'


@pytest.fixture
def case():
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


def test_a_whole_task_leaves_the_chat_and_nothing_else_does(case):
    person, q = case
    rest = memory.without(person, q["right"][0])
    assert "oiler" not in rest and "Yes, send it" not in rest  # its second turn goes too
    assert all(kept in rest for kept in ("Earlier things", "new roof", "Here is the draft", "Order a cake"))
    assert [t["workers"] for t in memory.turns(rest)[1]] == [["Roof Quote"], ["Cake Order"]]
    assert memory.newer(person, q["right"][0]) == 2


def test_a_task_that_began_before_the_chat_is_left_out(case):
    person, q = case
    person["requests"][q["right"][0]].insert(0, ["2027-09-09T08:00", "started earlier"])
    assert memory.without(person, q["right"][0]) is None
    assert "summary" in panels.exclusion(person, q, panels.MIXED["10"][0])


def test_only_messages_that_mean_something_without_the_chat(case):
    person, q = case
    assert "without the chat" in panels.exclusion(person, {**q, "hint": "short"}, panels.MIXED["10"][2])
    person["conversation"] += "\n" + _said("user_message", "12 11:00", "tell Bell & Co Boiler thanks").rstrip("\n")
    assert "another task" in panels.exclusion(person, q, panels.MIXED["10"][0])


def test_only_follow_ups_that_leave_the_worker_unnamed(case):
    person, q = case
    for arm in (arm for arms in panels.MIXED.values() for arm in arms):
        assert panels.panel(person, q, arm, 1)
        assert panels.exclusion(person, {**q, "kind": "return"}, arm) == "not a follow-up"
        named = {**q, "text": "ask Bell &amp; Co Boiler again"}
        assert panels.exclusion(person, named, arm) == "owner named in current request"
        quiet = {**person, "conversation": "Some other worker"}
        assert panels.exclusion(quiet, q, arm) == "owner absent from history"


def test_text_outside_the_messages_is_refused(case):
    person, _ = case
    with pytest.raises(ValueError, match="outside"):
        memory.turns(person["conversation"].replace("</poke_reply>\n", "</poke_reply>\nstray ", 1))


def test_the_four_cells_change_one_thing_each_and_the_right_worker_moves(case):
    person, q = case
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


def test_the_same_message_has_a_different_answer_after_each_draft(case):
    person, _ = case
    first, second = memory.drafts(person)
    assert [first["right"], second["right"]] == [["Bell & Co Boiler"], ["Roof Quote"]]
    assert first["conversation"].endswith("Shall I send it?</poke_reply>") and "roof" not in first["conversation"]
    assert first["moment"] == "2027-09-10T09:04"
    for arm in panels.SAME:
        for n in (1, 2, 3):
            one, two = [panels.panel(person, q, arm, n) for q in (first, second)]
            assert one["names"] == two["names"] and one["text"] == two["text"]
            assert {"Bell & Co Boiler", "Roof Quote"} <= set(one["names"]) and len(set(one["names"])) == int(
                arm.split(",")[0]
            )
    assert not panels.fits(first, "10") and not panels.fits(person["questions"][0], panels.SAME[0])
    lone = {**first, "drafters": first["right"]}
    assert "only one draft" in panels.exclusion(person, lone, panels.SAME[0])


@pytest.mark.parametrize("group", ["development", "test"])
def test_it_tells_known_habits_apart_on_the_real_people(tmp_path, group):
    """Every fake Poke gets the panels a paid run would send, and is graded by the same code. A habit scores nothing where
    its only source is gone. The fakes just match words, so how much they get right elsewhere depends on the messages."""
    data = {who: person for who, person in curve.load(PEOPLE).items() if who in plan.group(group)}
    enough = {"development": 0.9, "test": 0.4}[group]
    tasks = curve.tasks(data, list(panels.C), 3, models.HAIKU)
    score = {}
    for name, rule in rules.RULES.items():
        rows = {t["key"]: {"gave_to": [rule(t["input"])]} for t in tasks}
        found = curve.table(data, rows)
        score[name] = {arm: curve.share(found[arm]) for arm in panels.C}
        _, effects = curve.report(found, data, tmp_path / name, "test")
        score[name]["effects"] = {e["contrast"]: e["change"] for e in effects if e["experiment"] == "C"}
    for size, (both, chat, listed, neither) in panels.MIXED.items():
        same = f"{size}, same message"
        position, latest = score["last listed"], score["latest report"]
        assert max(position[a] for a in (both, chat, listed, neither, same)) < 0.25
        assert latest[same] == 1 and latest[both] == latest[listed] == 0
        only_list, only_chat, uses_both = score["list only"], score["chat only"], score["list and chat"]
        assert only_list[both] == only_list[listed] > enough and only_list[chat] == only_list[same] == 0
        assert only_chat[both] == only_chat[chat] > enough and only_chat[listed] == 0 and only_chat[same] == 1
        clear = 0.6 if group == "development" else 0
        assert min(uses_both[a] for a in (both, chat, same)) > 0.6 and uses_both[listed] > clear
        assert all(rule[neither] == 0 for rule in score.values())
        assert only_list["effects"][f"{size}: chat benefit when listed"] == 0
        assert only_chat["effects"][f"{size}: list benefit with the task in the chat"] == 0
        replaces = f"{size}: how far one replaces the other"  # 1 if either is as good as both, 0 if only one is used
        assert uses_both["effects"][replaces] > clear
        assert only_list["effects"][replaces] == only_chat["effects"][replaces] == 0
    splits = json.dumps((tmp_path / "last listed" / "memory.csv").read_text())
    assert "position,start" in splits and "10 or more" in splits


def test_a_note_that_poke_stays_quiet_belongs_to_its_turn():
    """OpenPoke also logs why Poke said nothing. The reader once did not know this entry and refused the chat."""
    user = '<user_message timestamp="2026-01-01 12:00:00">Hi</user_message>'
    report = '<agent_message timestamp="2026-01-01 12:02:00">[SUCCESS] A: Sent.</agent_message>'
    quiet = '<wait timestamp="2026-01-01 12:02:00">The user already knows.</wait>'
    after = '<user_message timestamp="2026-01-01 13:00:00">Bye</user_message>'
    head, found = memory.turns("\n".join([user, report, quiet, after]))
    assert head == "" and [t["workers"] for t in found] == [["A"], []]
    assert quiet in found[0]["raw"] and "".join(t["raw"] for t in found) == "\n".join([user, report, quiet, after])
