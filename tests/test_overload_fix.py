"""Experiment E changes only the list, and OpenPoke's own code writes it."""

import csv

import pytest

from evals.overload import __main__ as cli, curve, fix, jobs, models, panels, poke
from server.services.execution import shortlist

BOTH, LRU = panels.E[1], panels.E[0]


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


def test_only_the_list_differs_from_a_thousand_names(data):
    tasks = {t["key"]: t["input"] for t in curve.tasks(data, ["1000", *panels.E], 1, models.HAIKU)}
    for q in ("p-1", "p-2"):
        every = tasks[f"{q}/1000/1"]
        for arm in panels.E:
            short = tasks[f"{q}/{arm}/1"]
            assert len(short["names"]) < 21 and set(short["names"]) < set(every["names"])
            assert {k: short[k] for k in ("text", "moment", "conversation", "registry")} == {
                k: every[k] for k in ("text", "moment", "conversation", "registry")
            }
    assert tasks["p-1/LRU/1"]["names"][:2] == ["Task 0999", "Task 0998"]
    assert "Task 0007" in tasks[f"p-1/{BOTH}/1"]["names"] and "Task 0007" not in tasks["p-1/LRU/1"]["names"]
    assert "Latest result: To: Bob &amp; Co" in tasks["p-1/LRU/1"]["body"]


def test_a_list_knows_nothing_from_after_the_question(data):
    """The first draft is approved before the second one exists."""
    lists = fix.pages(data["p"], [LRU])
    first, second = lists["p-draft-1", LRU], lists["p-draft-2", LRU]
    assert first["names"][0] == "Task 0998" and "Task 0999" not in first["names"] and "0999" not in first["conversation"]
    assert second["names"][:2] == ["Task 0999", "Task 0998"]
    assert "not shown here: 989." in first["body"] and "not shown here: 990." in second["body"]


def test_counts_the_right_worker_on_the_list(data):
    found = fix.on_the_list(data, curve.tasks(data, ["1000", *panels.E], 2, models.HAIKU))
    assert {(r["kind"], r["arm"]): (r["listed"], r["questions"]) for r in found} == {
        ("draft", LRU): (2, 2),
        ("draft", BOTH): (2, 2),
        ("return", LRU): (0, 1),
        ("return", BOTH): (1, 1),
    }


def test_a_changed_card_needs_new_answers(data, monkeypatch):
    """The published answers to a thousand names stay valid."""

    def prints():
        return {t["key"]: t["print"] for t in curve.tasks(data, ["1000", LRU], 1, models.HAIKU)}

    before = prints()
    monkeypatch.setattr(shortlist, "_PREVIEW", 5)
    assert {key.split("/")[1] for key, value in prints().items() if value != before[key]} == {LRU}


def _asks_a_hidden_worker(body):
    page = "".join(block["text"] for block in body["messages"][0]["content"])
    assert "First request: Write to Bob" in page and "Task 0007" not in page
    call = dict(type="tool_use", id="1", name="send_message_to_agent")
    call["input"] = {"agent_name": "Task 0007", "instructions": "Chase it"}
    return dict(stop_reason="tool_use", content=[call], usage={"input_tokens": 1, "output_tokens": 1})


def test_poke_gets_this_list_and_can_still_reach_a_hidden_worker(data, tmp_path):
    """Through OpenPoke's real loop. Naming the right worker counts, even if the list doesn't have it."""
    tasks = [t for t in curve.tasks(data, [LRU], 1, models.HAIKU) if t["key"] == "p-1/LRU/1"]
    log, ledger = tmp_path / "answers.jsonl", tmp_path / "ledger.jsonl"
    rows = jobs.run(log, tasks, poke.route, models.HAIKU, ledger, 1, 1, rehearse=_asks_a_hidden_worker)
    assert curve.table(data, rows)[LRU] == {"p": {("p-1", 1): "right"}}


def test_the_report_compares_the_lists(data, tmp_path):
    tasks = curve.tasks(data, list(cli.EXPERIMENTS["E"]), 1, models.HAIKU)
    rows = {}
    for t in tasks:
        q, arm, _ = t["key"].split("/")
        right = {"p-1": "Task 0007", "p-draft-1": "Task 0998", "p-draft-2": "Task 0999"}.get(q, "Plumber")
        rows[t["key"]] = {"gave_to": [right if right in t["input"]["names"] or q == "p-2" else "Second lamp"]}
        if q == "p-1" and arm == "1000":
            rows[t["key"]] = {"gave_to": ["Second lamp"]}
    curve.report(curve.table(data, rows), data, tmp_path, "test")
    with (tmp_path / "effects.csv").open() as file:
        effects = {(r["kind"], r["contrast"]): float(r["change"]) for r in csv.DictReader(file)}
    assert effects == {
        ("return", "LRU minus 1000"): 0,
        ("return", "LRU + BM25 minus 1000"): 1,
        ("return", "LRU + BM25 minus LRU"): 1,
        ("new", "LRU minus 1000"): 0,
        ("new", "LRU + BM25 minus 1000"): 0,
        ("new", "LRU + BM25 minus LRU"): 0,
        ("draft", "LRU minus 1000, same message"): 0,
        ("draft", "LRU + BM25 minus 1000, same message"): 0,
        ("draft", "LRU + BM25 minus LRU"): 0,
    }
