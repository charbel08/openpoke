"""A and D with a short list. Only the list changes, and OpenPoke's own code writes it."""

import csv
import hashlib
import json
from datetime import datetime, timedelta
from functools import partial
from xml.etree import ElementTree

import pytest

from evals.overload import __main__ as cli, chronicle, chronicle_report, curve, fix, jobs, memory, models, panels, poke
from evals.overload import plan, short
from server.agents.interaction_agent import tools
from server.services.execution import shortlist

LRU, WORDS, BOTH, CHECK = "LRU", "BM25", "LRU+BM25", "LRU+BM25+check"
SHORTER = [name for name, listing in panels.LISTS.items() if listing.recent or listing.matching]


def _chat(*entries):
    return "\n".join(f'<{tag} timestamp="{at}:00">{text}</{tag}>' for tag, at, text in entries)


@pytest.fixture
def data():
    """A thousand workers from last year. The last two sent drafts in the chat, and worker 7 was asked about a lamp."""
    workers = [f"Task {n:04}" for n in range(1000)]
    requests = {name: [[f"2026-{1 + n // 90:02}-01T{n % 24:02}:00", f"Job {n}"]] for n, name in enumerate(workers)}
    requests[workers[7]][0][1] = "Chase the floor lamp"
    requests[workers[998]] = [["2027-01-01T09:00", "Write to Ann"], ["2027-01-01T09:04", "Send it"]]
    requests[workers[999]] = [["2027-01-01T09:06", "Write to Bob"]]
    conversation = _chat(
        ("user_message", "2027-01-01 09:00", "write to Ann"),
        ("agent_message", "2027-01-01 09:02", "[SUCCESS] Task 0998: To: Ann"),
        ("user_message", "2027-01-01 09:04", "send it"),
        ("user_message", "2027-01-01 09:06", "write to Bob"),
        ("agent_message", "2027-01-01 09:08", "[SUCCESS] Task 0999: To: Bob &amp;amp; Co"),
    )
    old = dict(id="p-1", kind="return", text="Where is my lamp?", right=[workers[7]], similar=[], hint="")
    new = dict(id="p-2", kind="new", text="Find a plumber", right=[], similar=[], hint="")
    person = dict(
        person="p",
        today="2027-01-01T10:00",
        workers=workers,
        requests=requests,
        conversation=conversation,
        questions=[old, new],
    )
    return {"p": person}


def _tasks(data, arms, tries=1):
    cards = {
        who: [(at, name, "card", f"1\nMatter: {text}") for at, name, kind, text in fix.saved(p) if kind == "request"]
        for who, p in data.items()
    }
    return {t["key"]: t for t in curve.tasks(data, arms, tries, models.HAIKU, cards=cards)}


def test_only_the_list_differs_from_every_name(data):
    """At each size, the short list is chosen from the same workers whose names Poke sees otherwise."""
    tasks = _tasks(data, [*panels.A, *panels.SAME, *panels.SHORT], 2)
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


def test_the_word_search_finds_an_old_worker_that_was_not_used_recently(data):
    tasks = _tasks(data, ["1000", *panels.SHORT])
    lru, words, both, check = (tasks[f"p-1/1000, {name}/1"]["input"] for name in (LRU, WORDS, BOTH, CHECK))
    assert lru["names"][:2] == ["Task 0999", "Task 0998"] and "Task 0007" not in lru["names"]
    assert both["names"][:10] == lru["names"] and "Task 0007" in both["names"]
    assert check["body"] == both["body"] and "check" not in both
    assert words["names"][0] == "Task 0007" and set(both["names"]) == {*lru["names"], *words["names"]}
    assert "Latest result: To: Bob &amp; Co" in lru["body"] and "not shown here: 990." in lru["body"]


def test_a_list_knows_nothing_from_after_the_question(data):
    """The first draft is approved before the second one exists."""
    tasks = _tasks(data, [f"1000, same message, {LRU}"])
    first, second = (tasks[f"p-draft-{n}/1000, same message, {LRU}/1"]["input"] for n in (1, 2))
    assert first["names"][0] == "Task 0998" and "Task 0999" not in first["names"] and "0999" not in first["conversation"]
    assert second["names"][:2] == ["Task 0999", "Task 0998"]
    assert "not shown here: 989." in first["body"] and "not shown here: 990." in second["body"]


def test_draft_control_and_shortlists_use_the_same_available_workers(data, monkeypatch):
    # The original control includes both drafters even before the second one starts.
    frozen = _tasks(data, list(panels.SAME))
    observed = []
    render = poke.short_list

    def record(names, *args):
        observed.append(set(names))
        return render(names, *args)

    monkeypatch.setattr(poke, "short_list", record)
    arms = [*panels.SAME, *(a for a, (base, _) in panels.SHORT.items() if base in panels.SAME)]
    tasks = _tasks(data, arms)
    for i, arm in enumerate(panels.SAME):
        key = f"p-draft-1/{arm}/1"
        control = tasks[key]
        names = set(control["input"]["names"])
        assert "Task 0999" in frozen[key]["input"]["names"] and "Task 0999" not in names
        assert control["print"] != frozen[key]["print"]
        assert len(names) == control["pool_size"] == (10, 999)[i]
        assert observed.count(names) == len(SHORTER)
        assert "Task 0998" in names
        # The second draft has no future workers, so its paid control remains valid.
        last = f"p-draft-2/{arm}/1"
        assert tasks[last]["print"] == frozen[last]["print"]
    assert set(tasks["p-draft-1/10, same message/1"]["input"]["names"]) < set(
        tasks["p-draft-1/1000, same message/1"]["input"]["names"]
    )


def test_counts_the_right_worker_on_the_list(data, tmp_path):
    owners = {"p-1": ("return", "Task 0007"), "p-draft-1": ("draft", "Task 0998")}
    fix.on_the_list(owners, list(_tasks(data, ["1000", *panels.SHORT]).values()), tmp_path)
    with (tmp_path / "lists.csv").open() as file:
        found = {(r["kind"], r["list"], r["workers"]): (r["listed"], r["trials"]) for r in csv.DictReader(file)}
    assert found["return", LRU, "1000"] == ("0", "1") and found["return", BOTH, "1000"] == ("1", "1")
    assert found["return", WORDS, "1000"] == ("1", "1") and found["draft", WORDS, "999"] == ("0", "1")
    assert found["return", LRU, "10"] == found["draft", LRU, "999"] == ("1", "1")
    assert len(found) == 7 * len(SHORTER)  # every name always has the right one, so it isn't counted


def test_a_changed_card_needs_new_answers(data, monkeypatch):
    """The published answers to a list of every name stay valid."""

    def prints():
        return {key: t["print"] for key, t in _tasks(data, ["1000", f"1000, {LRU}"]).items()}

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
    tasks = [_tasks(data, [arm])[f"p-1/{arm}/1"]]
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
    tasks = [_tasks(data, arms)[f"p-1/{arm}/1"] for arm in arms]
    log, ledger = tmp_path / "answers.jsonl", tmp_path / "ledger.jsonl"
    rows = jobs.run(log, tasks, poke.route, models.HAIKU, ledger, 1, 1, rehearse=answer)
    found = curve.table(data, rows)
    assert found[arms[0]] == {"p": {("p-1", 1): "duplicate"}} and found[arms[1]] == {"p": {("p-1", 1): outcome}}
    before, after = (rows[f"p-1/{arm}/1"] for arm in arms)
    assert "checked" not in before and after["checked"][0]["name"] == "Lamp chaser"
    assert after["checked"][0]["shown"][0] == "Task 0007"
    assert (before["used"]["calls"], after["used"]["calls"]) == (1, 2)


def _stop_after_check(body, sent, reason):
    usage = dict(input_tokens=1, output_tokens=1)
    if len(body["messages"]) == 1:
        tool = dict(type="tool_use", name="send_message_to_agent")
        calls = [
            dict(tool, id=str(i), input=dict(agent_name=name, instructions="Go"))
            for i, name in enumerate([*sent, "Lamp chaser"])
        ]
        return dict(stop_reason="tool_use", content=calls, usage=usage)
    results = [json.loads(block["content"])["result"] for block in body["messages"][-1]["content"]]
    assert [r["status"] for r in results] == ["submitted"] * len(sent) + ["not_sent"]
    return dict(stop_reason=reason, content=[], usage=usage)


def _ack_then_choose(body):
    count = len(body["messages"])
    if count == 1:
        return _stop_after_check(body, ["Task 0999"], "end_turn")
    if count == 3:
        name, args = "send_message_to_user", {"message": "Checking."}
    else:
        assert count == 5
        name, args = "send_message_to_agent", {"agent_name": "Task 0007", "instructions": "Go"}
    call = dict(type="tool_use", name=name, id=str(count), input=args)
    return dict(stop_reason="tool_use", content=[call], usage=dict(input_tokens=1, output_tokens=1))


def test_sibling_dispatch_and_ack_do_not_end_a_pending_choice(data, tmp_path):
    arm = f"1000, {CHECK}"
    key = f"p-1/{arm}/1"
    tasks = [_tasks(data, [arm])[key]]
    rows = jobs.run(
        tmp_path / "answers", tasks, poke.route, models.HAIKU, tmp_path / "ledger", 1, 1, rehearse=_ack_then_choose
    )
    assert rows[key]["gave_to"] == ["Task 0999", "Task 0007"]
    assert rows[key]["used"]["calls"] == 3
    assert curve.table(data, rows)[arm]["p"]["p-1", 1] == "right plus extra"


def test_historical_pilot_answers_are_only_reusable_for_the_original_check(data, tmp_path):
    arms = [f"10, {BOTH}", f"10, {CHECK}"]
    history = curve.tasks(data, arms, 1, models.HAIKU, historical_check=True)
    current = curve.tasks(data, arms, 1, models.HAIKU)
    path = tmp_path / "answers.jsonl"
    path.write_text("".join(json.dumps({"key": t["key"], "print": t["print"]}) + "\n" for t in history))
    assert len(jobs.answers(path, history)) == len(history)
    assert set(jobs.answers(path, current)) == {t["key"] for t in history if CHECK not in t["key"]}
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["run", "--rehearse", "--cap", "1", "--historical-check"])
    with pytest.raises(ValueError, match="historical check pilot"):
        cli.execute(cli.parser().parse_args(["score", "--historical-check", "--people", "test"]))


def test_archived_checks_never_resume_even_with_identical_suggestions(data, tmp_path):
    arms = [f"10, {BOTH}", f"10, {CHECK}"]
    current = curve.tasks(data, arms, 1, models.HAIKU)
    previous = curve.tasks(data, arms, 1, models.HAIKU, published_check=True)
    pilot = curve.tasks(data, arms, 1, models.HAIKU, historical_check=True)
    for new, old, first in zip(current, previous, pilot, strict=True):
        if "check" in new["input"]:
            check = new["input"]["check"]
            assert old["input"]["check"] == {**check, "protocol": "batch-v2"}
            assert len({t["print"] for t in (new, old, first)}) == 3
        else:
            assert new == old == first
    path = tmp_path / "answers.jsonl"
    for archive in (previous, pilot):
        path.write_text("".join(json.dumps({"key": t["key"], "print": t["print"]}) + "\n" for t in archive))
        assert set(jobs.answers(path, current)) == {t["key"] for t in archive if CHECK not in t["key"]}
        with pytest.raises(ValueError, match="Archived"):
            jobs.run(path, archive, poke.route, models.HAIKU, tmp_path / "ledger", 1, rehearse=_reuses)


def test_published_check_requires_the_exact_saved_answers(data, tmp_path, monkeypatch):
    tasks = curve.tasks(data, [f"10, {CHECK}"], 1, models.HAIKU, published_check=True)
    rows = {t["key"]: dict(key=t["key"], print=t["print"], gave_to=["Lamp"]) for t in tasks}
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    monkeypatch.setitem(fix._PUBLISHED, "A+C", digest)
    path = tmp_path / "answers.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows.values()))
    assert fix.published_answers(path, tasks, "A+C") == rows
    with pytest.raises(ValueError, match="complete published"):
        fix.published_answers(path, tasks[:-1], "A+C")
    path.write_text(path.read_text().replace("Lamp", "Different worker"))
    with pytest.raises(ValueError, match="complete published"):
        fix.published_answers(path, tasks, "A+C")


def test_published_check_is_only_for_scoring_saved_trials():
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["run", "--rehearse", "--cap", "1", "--published-check"])
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["score", "--published-check", "--historical-check"])
    for args in ([], ["--rehearse", "--list", CHECK]):
        with pytest.raises(ValueError, match="published-check"):
            cli.execute(cli.parser().parse_args(["score", "--published-check", *args]))


@pytest.mark.parametrize(
    "sent, reason, outcome",
    [
        (["Task 0007"], "max_tokens", "right"),
        (["Task 0999"], "refusal", "wrong worker"),
        ([], "refusal", "refusal"),
        ([], "end_turn", "no worker"),
    ],
)
def test_a_stop_after_the_check_keeps_any_completed_handoffs(data, tmp_path, sent, reason, outcome):
    arm = f"1000, {CHECK}"
    key = f"p-1/{arm}/1"
    tasks = [_tasks(data, [arm])[key]]
    args = (tmp_path / "answers.jsonl", tasks, poke.route, models.HAIKU, tmp_path / "ledger.jsonl", 1, 1)
    answer = partial(_stop_after_check, sent=sent, reason=reason)
    rows = jobs.run(*args, rehearse=answer)
    row = rows[key]
    assert row["used"]["calls"] == 2 and row["gave_to"] == sent
    assert row["checked"][0]["name"] == "Lamp chaser"
    resumed = jobs.run(*args, rehearse=answer)
    assert resumed == rows and len(jobs.read(args[0])) == 1
    assert curve.table(data, resumed)[arm] == {"p": {("p-1", 1): outcome}}
    assert row.get("stop_reason") == (reason if reason in models.TERMINAL_STOPS and not sent else None)
    assert row.get("post_handoff_stop_reason") == (reason if sent else None)


def test_cached_mixed_stops_need_a_recorded_check_in_a_check_arm(data):
    arm = f"1000, {CHECK}"
    row = dict(gave_to=["Task 0007"], checked=[dict(name="Lamp chaser", shown=["Task 0007"])], stop_reason="refusal")
    assert curve.table(data, {f"p-1/{arm}/1": row})[arm]["p"]["p-1", 1] == "right"
    for trial, change in (
        ("1000", {}),
        (arm, {"checked": []}),
        (arm, {"checked": [dict(name="Lamp chaser", shown=["Missing"])]}),
        (arm, {"stop_reason": "unknown"}),
        (arm, {"post_handoff_stop_reason": "max_tokens"}),
    ):
        with pytest.raises(ValueError, match="Invalid stopped trial"):
            curve.table(data, {f"p-1/{trial}/1": {**row, **change}})


def test_d_scores_new_and_cached_mixed_stops(data):
    person = data["p"]
    question = dict(person["questions"][0], retention="linked")
    person.update(questions=[question], arms=(CHECK,), sizes=(1000,))
    row = dict(gave_to=["Task 0007"], checked=[dict(name="Lamp chaser", shown=["Task 0007"])])
    rows = {
        f"p-1/{CHECK}-1000/1": dict(row, stop_reason="max_tokens"),
        f"p-1/{CHECK}-1000/2": dict(row, post_handoff_stop_reason="refusal"),
        f"p-1/{CHECK}-1000/3": dict(row, gave_to=[], stop_reason="refusal"),
    }
    _, table = chronicle_report._table(data, rows)
    assert table[CHECK, 1000]["p"] == {("p-1", 1): "right", ("p-1", 2): "right", ("p-1", 3): "refusal"}


def test_the_check_only_knows_the_workers_in_the_matched_pool(data):
    """At 10 workers, the other 990 are registered but the list and the check leave them out."""
    tasks = _tasks(data, [f"10, {CHECK}", "10"])
    pool, check = set(tasks["p-1/10/1"]["input"]["names"]), tasks[f"p-1/10, {CHECK}/1"]["input"]["check"]
    assert set(check["names"]) == pool and {name for _, name, _, _ in check["entries"]} <= pool
    assert {card["name"] for card in check["example"]["similar_agents"]} <= pool


def test_another_wording_of_the_check_needs_new_answers(data, monkeypatch):
    def prints():
        return {key: t["print"] for key, t in _tasks(data, [f"1000, {BOTH}", f"1000, {CHECK}"]).items()}

    before, find = prints(), poke.tools.find_similar_agents

    def reworded(*args):
        found = find(*args)
        return found and tools.ToolResult(True, {**found.payload, "reason": "Are you sure?"})

    monkeypatch.setattr(poke.tools, "find_similar_agents", reworded)
    changed = {key for key, value in prints().items() if value != before[key]}
    assert changed == {f"p-1/1000, {CHECK}/1"}


def test_the_report_compares_the_lists(data, tmp_path, capsys):
    """Every name and LRU lose the old task when there are 1,000 workers."""
    rows = {}
    for key in _tasks(data, [*panels.A, *panels.SAME, *panels.SHORT]):
        q, arm, _ = key.split("/")
        right = {"p-1": "Task 0007", "p-draft-1": "Task 0998", "p-draft-2": "Task 0999"}.get(q, "Plumber")
        rows[key] = {"gave_to": ["Second lamp" if q == "p-1" and arm in ("1000", f"1000, {LRU}") else right]}
    curve.report(curve.table(data, rows), data, tmp_path, "test")
    with (tmp_path / "effects.csv").open() as file:
        effects = {(r["kind"], r["contrast"]): float(r["change"]) for r in csv.DictReader(file)}
    assert effects["return", "1000 minus 10"] == effects["return", f"{LRU}: 1000 minus 10"] == -1
    assert effects["return", f"{BOTH}: 1000 minus 10"] == 0
    assert effects["return", f"1000, {BOTH} minus 1000"] == effects["return", f"1000, {BOTH} minus 1000, {LRU}"] == 1
    assert effects["return", f"1000, {WORDS} minus 1000, {LRU}"] == 1
    assert effects["return", f"1000, {BOTH} minus 1000, {WORDS}"] == 0
    assert effects["draft", f"all available, same message, {BOTH} minus all available, same message"] == 0
    shown = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert ["average", "Every", "name", "100%", "100%", "100%", "100%", "50%"] in shown  # old and new tasks
    assert ["average", BOTH, *["100%"] * 5] in shown
    assert all(name in (tmp_path / "lists.svg").read_text() for name in ("Every name", *panels.LISTS))
    assert "BM25 shows up to 10 matches" in (tmp_path / "lists.svg").read_text()


def test_drafts_alone_or_with_b_do_not_plot_an_unrequested_a_shortlist():
    rows = [
        dict(kind="draft", arm=arm, right=1, trials=1)
        for arm in (*panels.SAME, *(f"{a}, {LRU}" for a in panels.SAME))
    ]
    assert curve._lists(rows, "C") is None
    rows.extend(dict(kind="return", arm=arm, right=1, trials=1) for arm in ("10", "1000"))
    assert curve._lists(rows, "B and C") is None


@pytest.mark.parametrize(
    "listing, note",
    [
        ("names+check", "Poke sees every name"),
        ("names+check+cards", "Poke sees every name"),
        ("BM25+cards", "BM25 shows up to 10 matches"),
        ("BM25+check", "BM25 shows up to 10 matches"),
        ("LRU+check", "LRU shows the 10 most recently used workers"),
        ("LRU+BM25+cards", "The short lists show 10 to 20"),
    ],
)
def test_a_caption_matches_the_display_and_check(listing, note):
    rows = [
        dict(kind="return", arm=arm, right=1, trials=1)
        for size in ("10", "1000") for arm in (size, f"{size}, {listing}")
    ]
    chart = curve._lists(rows, "test")
    caption = " ".join(node.text for node in ElementTree.fromstring(chart).iter() if node.get("font-size") == "14")
    assert note in caption
    assert ("The check shows" in caption) == ("+check" in listing)
    assert ("10 to 20" in caption) == listing.startswith("LRU+BM25")
    if "+check" in listing:
        assert chart.count('font-size="14"') >= 2  # wrap the longer caption on two-panel charts


def test_mixed_caption_gives_each_display_its_own_range():
    rows = [
        dict(kind="return", arm=arm, right=1, trials=1)
        for size in ("10", "1000") for arm in (size, *(f"{size}, {name}" for name in panels.LISTS))
    ]
    chart = curve._lists(rows, "test")
    assert "Poke sees every name" in chart
    assert "LRU shows the 10 most recently used workers" in chart
    assert "BM25 shows up to 10 matches" in chart
    assert "LRU+BM25 shows 10 to 20 distinct workers" in chart
    assert "The short lists show 10 to 20" not in chart


@pytest.mark.parametrize("arms", [("native", "names+check"), ("native", "names+check", "BM25+check")])
def test_d_caption_distinguishes_the_pool_from_the_short_list(arms):
    sizes = (10, 1000)
    rows = [dict(condition=arm, size=size, accuracy=1) for arm in arms for size in sizes]
    chart = chronicle_report._curves("test", rows, arms, sizes)
    assert "worker pool size" in chart and "Native and Names+check show every name" in chart
    assert ("short list" in chart) == ("BM25+check" in arms)


@pytest.mark.parametrize("chosen", [["--experiment", "B"], ["--arms", panels.B[0]]])
def test_the_experiments_that_change_the_full_list_have_no_short_one(data, tmp_path, chosen):
    args = cli.parser().parse_args(["score", *chosen, "--list", LRU, "--out", str(tmp_path / "out")])
    with pytest.raises(ValueError, match="Short lists only work in A"):
        cli.run(args, tmp_path, data, None)
    assert not (tmp_path / "out").exists()


def test_short_lists_only_run_when_asked():
    assert not set(panels.SHORT) & {*panels.ARMS, *(arm for arms in cli.EXPERIMENTS.values() for arm in arms)}
    assert cli.parser().parse_args(["score"]).list == []


@pytest.fixture(scope="module")
def long_chat():
    return chronicle.cohort(["ellen"], cli.HERE / "chronology", False)


def test_the_long_chat_logs_every_request_and_result(long_chat):
    person = long_chat["ellen"]
    log, episodes = fix.replayed(person), person["replay"]["episodes"].values()
    assert sum(kind == "result" for _, _, kind, _ in log) == sum(e["reports"] for e in episodes)
    assert sum(kind == "request" for _, _, kind, _ in log) == sum(len(g["names"]) for e in episodes for g in e["gave"])
    assert {name for _, name, _, _ in log} <= set(person["workers"]) and log == sorted(log, key=lambda e: e[0])


@pytest.mark.parametrize("who", plan.group("test"))
def test_the_short_chat_only_logs_results_of_dispatched_turns(who):
    person = short.source(who)
    log = fix.replayed(person)
    requests = {(datetime.fromisoformat(at), name) for at, name, kind, _ in log if kind == "request"}
    reports = [(at, name, text) for at, name, kind, text in log if kind == "result"]
    assert set(memory.reports(person["conversation"])) < set(reports)
    assert all((datetime.fromisoformat(at) - timedelta(minutes=2), name) in requests for at, name, _ in reports)
    # Aisha t1217 and Marcus t1204 each sent one reply to two workers. The log lost their dispatch order.
    ambiguous = {"aisha": "2027-09-05T10:06", "marcus": "2027-08-31T18:33"}
    assert ambiguous.get(who) not in {at for at, _, _ in reports}
    assert len(reports) == sum(task.get("reports", 0) for task in person["tasks"]) - (who in ambiguous)


def test_short_chat_results_follow_the_worker_asked_on_each_turn(monkeypatch):
    first, draft, second, sent = (f"2027-01-01T09:0{minute}" for minute in (0, 2, 4, 6))
    monkeypatch.setattr(plan, "plan", lambda who: {"topics": [{"id": "t", "at": first}]})
    task = dict(id="t", text="Write", report="Draft", reply="Yes", second_report="Sent", workers=["A", "B"], reports=2)
    person = dict(person="p", conversation="", tasks=[task])
    asked = [(first, "A", "Write"), (draft, "A", "Check"), (second, "B", "Send")]
    assert fix._short_reports(person, asked) == [(draft, "A", "Draft"), (sent, "B", "Sent")]
    task["reports"] = 1
    assert fix._short_reports(person, asked[:2]) == [(draft, "A", "Draft")]
    assert fix._short_reports(person, asked[2:]) == [(sent, "B", "Sent")]
    assert fix._short_reports(person, asked) == []  # conflicting records cannot identify the missing report

    # If the report itself survives, it identifies the sender even on a multi-worker handoff.
    task["reports"] = 2
    person["conversation"] = _chat(("agent_message", "2027-01-01 09:06", "[SUCCESS] B: Sent to Anne"))
    assert fix._short_reports(person, [*asked, (second, "A", "Review")]) == [
        (draft, "A", "Draft"),
        (sent, "B", "Sent to Anne"),
    ]


def test_d_compares_the_lists_on_the_untouched_chat(long_chat, tmp_path):
    whole = long_chat["ellen"]
    person = {**whole, "arms": ("native", LRU, WORDS, BOTH, CHECK), "sizes": (10, 1000)}
    tasks = {t["key"]: t for t in chronicle.tasks({"ellen": person})}
    archived = chronicle.tasks({"ellen": {**person, "arms": ("native", CHECK), "sizes": (10,)}}, published_check=True)
    for t in archived:
        assert (t["print"] != tasks[t["key"]]["print"]) == (CHECK in t["key"])
    before = {t["key"]: t["print"] for t in chronicle.tasks({"ellen": {**whole, "sizes": (10, 1000)}})}
    assert len(tasks) == 45 * 3 * 2 * 5 and all(before[k] == t["print"] for k, t in tasks.items() if "/native-" in k)
    for key, task in tasks.items():
        q, arm, n = key.split("/")
        name, _, size = arm.partition("-")
        every = tasks[f"{q}/native-{size}/{n}"]["input"]
        assert task["input"]["conversation"] == every["conversation"] and set(task["input"]["names"]) <= set(every["names"])
        assert name == "native" or len(task["input"]["names"]) <= 20
    owners = {q["id"]: q["right"][0] for q in person["questions"]}
    rows = {}
    for key, task in tasks.items():
        owner = owners[key.split("/")[0]]
        rows[key] = {"gave_to": [owner if owner in task["input"]["names"] else "Another"]}
    chronicle.baselines({"ellen": person}, list(tasks.values()), tmp_path, "fake")
    chronicle_report.report({"ellen": person}, rows, tmp_path, "fake")
    with (tmp_path / "effects.csv").open() as file:
        effects = {r["contrast"]: float(r["change"]) for r in csv.DictReader(file)}
    assert effects[f"{LRU} minus native at 1000"] == -1 and effects[f"{BOTH} minus {LRU} at 1000"] == 1
    assert effects[f"{WORDS} minus {LRU} at 1000"] == 1 and effects[f"{BOTH} minus {WORDS} at 1000"] == 0
    assert "short list" in (tmp_path / "curves.svg").read_text()
