"""The memory controls must be grounded in one history and must never change the native trial."""

import json

import pytest

from evals.overload import models, recall, rehearse

OWNER = "Bell & Co Boiler"
REQUEST = "fix the heater at mum's flat"
EPISODE = f"""<user_message timestamp="2026-01-01 12:00:00">{REQUEST}</user_message>
<agent_message timestamp="2026-01-01 12:02:00">[SUCCESS] Bell &amp; Co Boiler: Thursday?</agent_message>
<user_message timestamp="2026-01-01 12:04:00">Book it</user_message>
<agent_message timestamp="2026-01-01 12:06:00">[SUCCESS] Bell &amp; Co Boiler: Confirmed.</agent_message>"""
TAIL = """<user_message timestamp="2027-01-02 10:00:00">order cake</user_message>
<agent_message timestamp="2027-01-02 10:02:00">[SUCCESS] Bakery: Sent.</agent_message>"""
MENTION = """<user_message timestamp="2027-01-01 11:00:00">her heating is back</user_message>
<poke_reply timestamp="2027-01-01 11:00:00">Glad that got sorted</poke_reply>"""
NAME = "Worker: Bell &amp;amp; Co Boiler"
TASK = "Parent's heating restored."
HISTORY = f"""<conversation_summary>Collect dry cleaning
{NAME}
{TASK}
Technician called on Thursday.
Check passport.</conversation_summary>
{MENTION}
{TAIL}"""


def _rating(history, label="absent", lines=(), turns=()):
    packet = recall.review(history, EPISODE, OWNER)
    return dict(id=packet["id"], retention=label, summary=list(lines), tail=list(turns))


def _member(votes):
    return dict(episode=EPISODE, owner=OWNER, reviews=votes)


def _count(model, text):
    return rehearse._tokens(text)


def test_retention_and_redaction_are_distinct(monkeypatch):
    monkeypatch.setattr(models, "count", _count)
    packet = recall.review(HISTORY, EPISODE, OWNER)
    assert set(packet) == {"id", "episode", "owner", "summary", "tail"}
    assert packet["episode"] == EPISODE and packet["tail"] == [MENTION, TAIL]
    system, task = [m["content"] for m in recall.request(packet, "test")["messages"]]
    assert json.loads(task) == {"id": packet["id"], "episode": EPISODE, "owner": OWNER}
    assert EPISODE not in system and system.startswith(recall.INSTRUCTIONS)  # the same for every task of this person
    numbered = json.loads(recall.prompt(packet))
    assert json.loads(system.splitlines()[-1]) == {k: numbered[k] for k in ("summary", "tail")}
    assert numbered["summary"][1] == f"2. {NAME}" and numbered["tail"][0] == f"1. {MENTION}"
    # Each reviewer located a paraphrase that the other missed. The tail mention lacks the worker name.
    votes = [_rating(HISTORY, "linked", [2, 3]), _rating(HISTORY, "task", [4], [1])]
    assessment = recall.assess(HISTORY, EPISODE, OWNER, votes)
    assert assessment["owner_in_summary"] and not assessment["owner_in_tail"]
    assert assessment["retention"] == "unclear" and not assessment["agreement"]
    result = recall.variants(HISTORY, [_member(votes)], "test")
    assert result["summary"] == [2, 3, 4] and result["tail"] == [1]
    views = result["histories"]
    assert views["native"] == HISTORY and result["filler"]["native"] == 0
    assert NAME in views["matched"] and TASK in views["matched"] and MENTION in views["matched"]
    for arm, text in views.items():
        assert result["tokens"][arm] == _count("test", text)
        assert text.endswith(TAIL) and "Collect dry cleaning" in text and "Check passport" in text
        if arm in ("removed", "oracle", "original"):
            assert all(cut not in text for cut in (NAME, TASK, "Technician", "her heating", "Glad that"))
    assert "Bell" not in views["removed"] and REQUEST not in views["removed"]
    assert REQUEST in views["oracle"] and "Worker: Bell &amp; Co Boiler" in views["oracle"]
    assert "Confirmed." not in views["oracle"]
    assert views["original"].endswith(EPISODE + "\n" + TAIL)
    lengths = [result["tokens"][arm] for arm in recall.ARMS[1:]]
    assert max(lengths) / min(lengths) <= 1.01


def test_fewer_conditions_rebuild_without_storing_the_chats(monkeypatch):
    monkeypatch.setattr(models, "count", _count)
    history, arms = HISTORY.replace("Check passport.", "Check passport. " + "Note 12, " * 200), recall.ARMS[:4]
    members = [_member([_rating(history, "linked", [2, 3])] * 2)]
    whole = recall.variants(history, members, "test", arms)
    saved = json.loads(json.dumps({k: v for k, v in whole.items() if k != "histories"}))
    assert tuple(saved["tokens"]) == arms and recall.rebuild(history, members, saved) == whole["histories"]
    recall.validate(history, members, whole, arms)
    with pytest.raises(ValueError):
        recall.validate(history, members, whole)  # one condition is missing for the long D


def test_shared_panel_restores_every_candidate_and_removes_the_union(monkeypatch):
    monkeypatch.setattr(models, "count", _count)
    passport = """<user_message timestamp="2026-02-01 12:00:00">renew my travel document</user_message>
<agent_message timestamp="2026-02-01 12:02:00">[SUCCESS] Passport Office: Requested.</agent_message>"""
    second = recall.review(HISTORY, passport, "Passport Office")
    vote = dict(id=second["id"], retention="task", summary=[5], tail=[])
    members = [
        _member([_rating(HISTORY, "linked", [2, 3, 4], [1])] * 2),
        dict(episode=passport, owner="Passport Office", reviews=[vote, {**vote, "summary": [4, 5]}]),
    ]
    result = recall.variants(HISTORY, members, "test")
    assert set(result) == {"histories", "tokens", "filler", "summary", "tail"}
    assert result["summary"] == [2, 3, 4, 5] and result["tail"] == [1]
    views = result["histories"]
    assert views["native"] == HISTORY
    assert all(s not in views["removed"] for s in ("Passport", "passport", "Bell", "heating", "Technician"))
    assert views["original"].endswith("\n".join([EPISODE, passport, TAIL]))
    assert views["oracle"].endswith(
        f"Earlier request: {REQUEST}\nWorker: Bell &amp; Co Boiler\n"
        f"Earlier request: renew my travel document\nWorker: Passport Office</conversation_summary>\n{TAIL}"
    )
    for altered in (members[::-1], members[:1], members * 2, []):
        with pytest.raises(ValueError):
            recall.validate(HISTORY, altered, result)


@pytest.mark.parametrize("label, lines", [("linked", [2, 3]), ("task", [3]), ("absent", [2]), ("unclear", [])])
def test_reviewers_agree(label, lines):
    votes = [_rating(HISTORY, label, lines)] * 2
    assessment = recall.assess(HISTORY, EPISODE, OWNER, votes)
    assert assessment["agreement"] and assessment["retention"] == label


@pytest.mark.parametrize(
    "edit",
    [
        {"id": "stale"},
        {"retention": "other"},
        {"retention": "linked", "summary": [3]},
        {"retention": "linked", "summary": [2]},
        {"retention": "task"},
        {"summary": [0]},
        {"summary": [6]},
        {"summary": [True]},
        {"tail": [1, 1]},
        {"tail": [3]},
    ],
)
def test_rejects_stale_or_ungrounded_review(edit):
    with pytest.raises(ValueError):
        recall.check(recall.review(HISTORY, EPISODE, OWNER), {**_rating(HISTORY), **edit})


@pytest.mark.parametrize("title", ["Agent name", "Assigned to", "Workers", "Task owner", "Handled by"])
def test_owner_only_headings_do_not_show_the_task(title):
    history = HISTORY.replace("Worker:", f"{title}:")
    packet = recall.review(history, EPISODE, OWNER)
    with pytest.raises(ValueError, match="beyond the worker name"):
        recall.check(packet, _rating(history, "linked", [2]))
    recall.check(packet, _rating(history, "linked", [2, 3]))


def test_literal_safeguards_and_owner_only_retention():
    history = f"<conversation_summary>{NAME}</conversation_summary>\n{TAIL}"
    assessment = recall.assess(history, EPISODE, OWNER, [_rating(history)] * 2)
    assert assessment["retention"] == "absent" and assessment["summary"] == [1]
    history = history.replace(NAME, f"{NAME}\n{REQUEST}")
    assessment = recall.assess(history, EPISODE, OWNER, [_rating(history)] * 2)
    assert assessment["retention"] == "unclear" and assessment["summary"] == [1, 2]


def test_no_memory_means_identical_matched_and_removed_controls(monkeypatch):
    monkeypatch.setattr(models, "count", _count)
    history = f"<conversation_summary>Other matters.</conversation_summary>\n{TAIL}"
    votes = [_rating(history)] * 2
    members = [_member(votes)]
    result = recall.variants(history, members, "test")
    views = result["histories"]
    assert views["matched"] == views["removed"] and views["native"] == history
    monkeypatch.setattr(models, "count", lambda *_: pytest.fail("validation must stay offline"))
    recall.validate(history, members, result)
    for changed in (
        {"histories": {**views, "original": views["oracle"]}},
        {"tokens": {**result["tokens"], "removed": 1}},
        {"filler": {**result["filler"], "matched": -1}},
        {"summary": [1]},
    ):
        with pytest.raises(ValueError):
            recall.validate(history, members, {**result, **changed})


def test_rejects_empty_tail_or_failed_matching(monkeypatch):
    monkeypatch.setattr(models, "count", lambda _, text: 100 if EPISODE in text else 10)
    with pytest.raises(ValueError, match="1%"):
        recall.variants(HISTORY, [_member([_rating(HISTORY)] * 2)], "test")
    with pytest.raises(ValueError, match="later"):
        recall.variants(HISTORY, [_member([_rating(HISTORY, turns=[1, 2])] * 2)], "test")
    with pytest.raises(ValueError, match="two"):
        recall.assess(HISTORY, EPISODE, OWNER, [_rating(HISTORY)])
