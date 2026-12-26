"""Check historical membership, prompt masking and scoring without a provider."""

import json
from dataclasses import replace
from datetime import datetime

import pytest

from evals import score, shown
from evals.cases import STRESS, TRIES, SavedChat, _named_in
from evals.labels import DIRECT, REUSE
from server.services.conversation import get_conversation_log, get_working_memory_log
from server.services.execution import get_agent_roster, get_execution_agent_logs
from server.utils import timezones


def test_chronological_membership_needs_no_labels(chat):
    assert not chat.workers_for(chat.messages[0])
    for m in chat.messages + chat.followups:
        roster = chat.workers_for(m)
        assert set(m.right) <= set(roster)
        assert roster == [w for w in chat.workers if chat._history[w][0].split('"')[1] < m.at]
        changed = replace(m, topic="different", right=("imaginary",), conversation="")
        assert roster == chat.workers_for(changed, "chronological", 3)
    by_id = {m.id: m for m in chat.messages}
    assert "Pearl Dental Check-up Request" in chat.workers_for(by_id["v163"])
    assert "Atlas Air Compensation Payment Check" not in chat.workers_for(by_id["v206"])


def test_request_cutoff_is_strict_on_disk_and_in_retrieval(chat):
    name = chat.workers[0]
    log = get_execution_agent_logs()
    first, second = [line.split('"')[1] for line in chat._history[name] if line.startswith("<agent_request")][:2]
    turn = replace(chat.messages[0], at=first)
    assert name not in chat.workers_for(turn)
    turn = replace(turn, at=second)
    chat.set_up(turn, "chronological", 1)
    prior = list(log.iter_entries(name))
    assert all(stamp < second for _, stamp, _ in prior)
    requests = [(ts, body) for kind, ts, body in prior if kind == "agent_request"]
    assert chat.requests_for(turn)[name] == requests and len(requests) == 1


def test_each_trial_resets_state_and_the_clock(chat):
    m = chat.messages[10]
    chat.set_up(m, "chronological", 1)
    with chat.clock(m):
        assert timezones.now_in_user_timezone("%Y-%m-%d %H:%M:%S") == m.at
        assert timezones.now_in_user_timezone().tzinfo.key == "America/New_York"
        get_conversation_log().record_user_message("earlier try")
        get_execution_agent_logs().record_request("Ghost", "earlier try")
    assert timezones.datetime is datetime
    chat.set_up(m, "chronological", 2)
    assert not get_conversation_log().load_transcript()
    assert not get_working_memory_log().render_transcript()
    assert not list(get_execution_agent_logs().iter_entries("Ghost"))


def test_stress_views_are_matched_nested_and_have_unmentioned_distractors(chat):
    small, medium, full = [chat.messages_for(s) for s in STRESS]
    assert small == medium == full
    assert (len(full), sum(bool(m.right) for m in full)) == (119, 100)
    for m in full:
        for t in TRIES:
            few, more, all_names = [chat.candidates(m, size, t) for size in STRESS]
            assert (len(few), len(more)) == (10, 50)
            allowed = set(m.right).union(REUSE.get(m.id, ()))
            assert allowed <= set(few) <= set(more) <= set(all_names)
            assert all_names == chat.workers_for(m)
            assert len(set(few) - _named_in(m.conversation, chat.workers) - allowed) >= 2


@pytest.mark.parametrize("size,method", [("stress10", "server"), ("chronological", "recency"),
                                         ("chronological", "names"), ("chronological", "bm25"),
                                         ("chronological", "mix")])
def test_hidden_workers_still_exist_for_tools_and_scoring(chat, size, method):
    m = next(m for m in chat.messages if m.id == "v206")
    prior = chat.set_up(m, size, 1)
    with shown.display(chat, m, size, 1, method, 10):
        visible = shown.roster_stats(chat.page(m))["shown"]
        assert len(visible) == 10 and get_agent_roster().get_agents() == prior
    assert shown.roster_stats(chat.page(m))["shown"] == prior
    hidden = next(w for w in prior if w not in visible and w not in m.right)
    row = {"message": m.id, "listed": size, "try": 1, "gave_to": [hidden]}
    assert score.mark_all(chat, [row])[m.id, size, 1] == score.WRONG


def test_holdout_is_a_separate_snapshot(chat):
    probes = chat.messages_for("holdout")
    assert len(set(m.id for m in probes)) == len(probes) == 12
    assert sum(bool(m.right) for m in probes) == 8
    assert not {m.id for m in probes} & {m.id for m in chat.messages + chat.followups}
    for m in probes:
        requests = chat.requests_for(m, "holdout")
        assert len(requests) == 28 and not requests.keys() & set(chat.workers)
        assert set(m.right) <= requests.keys()
        assert all(len(entries) == 1 and entries[0][0] < m.at for entries in requests.values())


def test_routing_policy_and_errors_are_reported_separately(chat, tmp_path, monkeypatch):
    monkeypatch.setattr(score, "RESULTS", tmp_path)
    def write(name, answers, size="chronological", fixture=None):
        with (tmp_path / f"{name}.jsonl").open("w") as f:
            for mid, result in answers.items():
                row = dict(message=mid, listed=size, model="mock", method="server", cost=0.01, version="v",
                           fixture=fixture or chat.fingerprint(size), latency_ms=100, prompt_tokens=75)
                row["try"] = 1
                row.update(result)
                print(json.dumps(row), file=f)

    write("after", {"v206": {"gave_to": ["Atlas Air Lisbon Flights"]}, "v241": {"gave_to": []},
                    "v163": {"gave_to": ["Pearl Dental Check-up Request"]}, "v291": {"gave_to": ["Birthday Reminders"]},
                    "v301": {"error": "timeout", "unknown_cost": 0.02}})
    write("before", {"v206": {"gave_to": ["Made up"]}})
    output = score.report(chat, "after", "before")
    for text in ["4/354 tries  INCOMPLETE", "Required returns (1)", "1 no worker (reply ungraded)",
                 "1 allowed reuse, 1 false reuse", "1 errors", "up to $0.02000 more", "p95 100 ms",
                 "paired returns 1", "+100.0 points (one topic, no interval)"]:
        assert text in output
    write("other", {"v206": {"gave_to": []}}, size="stress10")
    assert "no matching return tries" in score.report(chat, "after", "other")
    write("stale", {"v206": {"gave_to": []}}, fixture="older")
    with pytest.raises(SystemExit, match="incompatible"):
        score.report(chat, "stale")


def test_saved_answers_outlive_label_changes_but_not_data_changes(tmp_path, chat):
    def changed(edit, size="chronological"):
        other = SavedChat(tmp_path)
        edit(other)
        return other.fingerprint(size) != chat.fingerprint(size)

    def relabel(other):
        other.messages = [replace(m, right=(), topic="another") for m in other.messages]

    def reword(other):
        other.messages[5] = replace(other.messages[5], text="Something else")

    def rewrite_log(other):
        other._history[other.workers[0]] = [line.replace("Tessa", "Tess") for line in other._history[other.workers[0]]]

    def move_worker(other):
        other._first[other.workers[0]] = "2027-03-01 00:00:00"

    assert not changed(lambda other: None) and not changed(relabel)
    assert all(changed(edit) for edit in (reword, rewrite_log, move_worker))
    assert not changed(reword, "holdout")  # each replay stands alone


def test_the_saved_list_size_run_still_gives_the_published_result(chat):
    output = score.report(chat, "stress")
    for text in ["right 93.3%, misplaced 5.0% (14 duplicate, 0 wrong)", "right 85.5%, misplaced 9.6% (25 duplicate, 2 wrong)",
                 "right 83.7%, misplaced 12.8% (33 duplicate, 3 wrong)", "957 answers, 0 errors, $4.04402 charged",
                 "One accepted worker (237)  right 92.4%, misplaced 5.5%",
                 "One accepted worker (237)  right 84.0%, misplaced 12.2%",
                 "29 of 33 duplicates were told of a contact the right worker had been given"]:
        assert text in output
    # A drop of 9.6 points must never read as 10, which was the mark set before the run.
    assert "Right:     -9.6 points" in output.split("stressall vs stress10")[1]
    assert "Right:     -8.4 points" in output.split("stressall vs stress10, one accepted worker")[1]
    rows = score.read_answers(score.RESULTS / "stress.jsonl")
    required = {r["message"] for r in rows if r["listed"] == "stressall"} & {
        m.id for m in chat.messages_for("stressall") if m.right and m.id not in DIRECT}
    listed = [len(r["shown"]) for r in rows if r["listed"] == "stressall" and r["message"] in required]
    assert (len(required), min(listed), max(listed), sum(r["calls"] for r in rows)) == (94, 53, 150, 980)


def test_the_saved_shortlist_runs_still_give_the_published_table(chat):
    published = {"full": ("81.5%", "94.4%", "24 created, 4 allowed", "85.5%", ""),
                 "bm25": ("90.4%", "87.0%", "23 created, 5 allowed", "90.6%", "+5.1 points (95% interval +0.9 to +9.6)"),
                 "mix": ("90.4%", "94.4%", "23 created, 6 allowed", "92.2%", "+6.7 points (95% interval +2.9 to +10.7)")}
    for name, (returning, followup, new, overall, gain) in published.items():
        output = score.report(chat, name, "full" if gain else "")
        for line in [f"Required returns (303)  right {returning}", f"Required returns (54)  right {followup}",
                     f"New topics (30)  {new}", f"Overall (149 messages)  right choice {overall}", "408 answers, 0 errors"]:
            assert line in output, (name, line)
        assert not gain or f"{name} vs full  {gain}" in output.split("Overall")[1]
    assert "mix vs bm25  +1.6 points (95% interval -1.4 to +4.5)" in score.report(chat, "mix", "bm25").split("Overall")[1]


def test_overall_gives_each_message_equal_weight_and_skips_direct_answers():
    direct = next(iter(DIRECT))
    marks = {("a", "chronological", 1): score.RIGHT, ("a", "chronological", 2): score.WRONG,
             ("a", "chronological", 3): score.NOBODY, ("b", "chronological", 1): score.ALLOWED,
             ("c", "followups", 1): score.EXTRA, (direct, "chronological", 1): score.RIGHT,
             ("a", "stress10", 1): score.RIGHT}
    assert score.overall(score.replayed(marks)) == "Overall (3 messages)  right choice 44.4%"  # (1/3 + 1 + 0) / 3


def test_a_duplicate_counts_as_informed_only_with_a_contact_from_the_right_workers_requests(chat):
    m = next(m for m in chat.messages if m.id == "v132")
    back = {(m.id, 1): score.DUPLICATE}

    def informed(text, marks=back):
        row = {"message": m.id, "try": 1, "instructions": [text]}
        return score.informed_duplicates(chat, "stressall", [row], marks)

    assert informed("Ask cards@danversbank.example about it")[0].startswith("  1 of 1")
    assert informed(f"Search {score.USER} for headphones")[0].startswith("  0 of 1")
    assert informed("Write to someone@else.example")[0].startswith("  0 of 1")
    assert informed("cards@danversbank.example", {(m.id, 1): score.RIGHT}) == []
