"""Every combination of LRU, BM25, the check and matter cards. OpenPoke's own code writes the cards and the lists."""

import json
import multiprocessing

import httpx
import pytest

from evals.overload import __main__ as cli, cards, curve, fix, jobs, models, panels, plan, poke
from evals.overload.models import Failed, Ledger, Line

WORKERS = [f"Task {n:04}" for n in range(1000)]


def _card(matter, status="Asked for it"):
    return f"Matter: {matter}\nPeople: Ann\nStatus: {status}\nAlso: thing, errand"


@pytest.fixture
def data():
    """A thousand workers from last year. Worker 7 was asked twice, and nothing it was told mentions a lamp."""
    requests = {name: [[f"2026-{1 + n // 90:02}-01T{n % 24:02}:00", f"Job {n}"]] for n, name in enumerate(WORKERS)}
    requests[WORKERS[7]] = [["2026-01-01T07:00", "Chase the shop"], ["2026-03-01T07:00", "Chase it again"]]
    asked = dict(id="p-1", kind="return", text="Where is my lamp?", right=[WORKERS[7]], similar=[], hint="")
    chat = '<user_message timestamp="2026-12-31 09:00:00">hello</user_message>'
    return {
        "p": dict(
            person="p", today="2027-01-01T10:00", workers=WORKERS, requests=requests, conversation=chat, questions=[asked]
        )
    }


@pytest.fixture
def written():
    """Cards for three workers. The last one for worker 7 is from after the question."""
    return {
        "p": [
            ("2026-01-01T07:00", WORKERS[7], "card", "1\n" + _card("An order from the shop")),
            ("2026-01-01T08:00", WORKERS[8], "card", "1\n" + _card("Tickets")),
            ("2026-03-01T07:00", WORKERS[7], "card", "2\n" + _card("A floor lamp")),
            ("2026-12-01T03:00", WORKERS[999], "card", "1\n" + _card("A haircut")),
            ("2027-02-01T07:00", WORKERS[7], "card", "3\n" + _card("A returned lamp")),
        ]
    }


@pytest.fixture
def model(tmp_path, monkeypatch):
    """Replies with the next answer in the list, and keeps what it was sent."""
    seen, script = [], []

    def answer(body):
        seen.append(body)
        said = script.pop(0)
        if isinstance(said, Exception):
            raise said
        reason, content = said if isinstance(said, tuple) else ("end_turn", [{"type": "text", "text": said}])
        return {"stop_reason": reason, "content": content, "usage": {"input_tokens": 1, "output_tokens": 1}}

    monkeypatch.setattr(httpx, "AsyncClient", httpx.AsyncClient)  # put back what poke.use replaces
    poke.use(models.HAIKU)
    monkeypatch.setattr(Line, "ledger", Ledger(tmp_path / "s.jsonl", 100.0, multiprocessing.Value("d", 0.0)))
    monkeypatch.setattr(Line, "rehearse", staticmethod(answer))
    Line.reset()
    return seen, script


def _pages(data, written, *names):
    found = curve.tasks(data, ["1000", *(f"1000, {name}" for name in names)], 1, models.HAIKU, cards=written)
    return {t["key"].split("/")[1].removeprefix("1000").removeprefix(", "): t["input"] for t in found}


def test_every_combination_has_its_own_name():
    """Without a shortlist or a check, enabling cards is identical to the original names-only control."""
    shown = {"names": (0, 0), "LRU": (10, 0), "BM25": (0, 10), "LRU+BM25": (10, 10)}
    expected = {
        name + "+check" * check + "+cards" * on: (*limits, 5 * check, on)
        for name, limits in shown.items() for check in (0, 1) for on in (0, 1)
        if name != "names" or check
    }
    assert {name: tuple(listing) for name, listing in panels.LISTS.items()} == expected and len(expected) == 14


def test_cards_replace_requests_on_the_list_and_in_the_search(data, written):
    pages = _pages(data, written, "LRU", "LRU+cards", "BM25", "BM25+cards", "LRU+BM25+cards")
    assert pages["BM25"]["names"] == []  # "lamp" is only on the card
    found = pages["BM25+cards"]
    assert found["names"] == [WORKERS[7]] and "A floor lamp" in found["body"]
    assert "An order from the shop" not in found["body"] and "A returned lamp" not in found["body"]
    assert "Chase the shop" not in found["body"]
    # A card is not a use, so both show the same workers. One without a card keeps its request.
    recent, carded = pages["LRU"], pages["LRU+cards"]
    assert recent["names"] == carded["names"] and carded["names"][0] == WORKERS[999]
    assert "Job 999" in recent["body"] and "Job 999" not in carded["body"] and "A haircut" in carded["body"]
    assert "Job 998" in carded["body"]
    assert pages["LRU+BM25+cards"]["names"] == [*carded["names"], WORKERS[7]]


def test_cards_change_nothing_for_the_other_lists(data, written):
    others = [f"1000, {name}" for name, listing in panels.LISTS.items() if not listing.cards]
    alone = curve.tasks(data, others, 1, models.HAIKU)
    together = curve.tasks(data, [f"1000, {name}" for name in panels.LISTS], 1, models.HAIKU, cards=written)
    prints = {t["key"]: t["print"] for t in together}
    assert len(alone) == 7 and all(prints[t["key"]] == t["print"] for t in alone)
    with pytest.raises(ValueError, match="needs the workers' matter cards"):
        curve.tasks(data, ["1000, LRU+cards"], 1, models.HAIKU)


def test_the_check_with_every_name_keeps_the_original_page(data, written):
    pages = _pages(data, written, "names+check", "names+check+cards")
    for name in ("names+check", "names+check+cards"):
        check = pages[name].pop("check")
        assert pages[name] == pages[""] and check["limit"] == 5 and check["names"] == WORKERS


@pytest.mark.parametrize("base", ["names", "LRU"])
@pytest.mark.parametrize("finds", [False, True])
def test_the_check_searches_the_cards_only_when_they_are_on(data, written, model, base, finds):
    """Poke proposes a new worker, sees who is similar, and picks worker 7 if it is there."""
    seen, script = model
    name = base + "+check" + "+cards" * finds
    pages = _pages(data, written, name)

    def send(to):
        call = {"type": "tool_use", "id": to, "name": "send_message_to_agent"}
        return "tool_use", [{**call, "input": {"agent_name": to, "instructions": "Find it"}}]

    script += [send("Lamp Delivery"), send(WORKERS[7] if finds else "Lamp Delivery")]
    row = poke.route(**json.loads(json.dumps(pages[name])))  # as another process would get it
    if base == "names":
        page = "".join(b["text"] for b in seen[0]["messages"][0]["content"])
        assert page == poke.prompt(**pages[""]) and "Matter:" not in page
    if not finds:  # nobody was told about a lamp, so there is nothing to suggest
        assert len(seen) == 1 and "checked" not in row and row["gave_to"] == ["Lamp Delivery"]
        return
    assert row["gave_to"] == [WORKERS[7]] and row["checked"] == [{"name": "Lamp Delivery", "shown": [WORKERS[7]]}]
    (result,) = json.loads(seen[1]["messages"][-1]["content"][0]["content"])["result"]["similar_agents"]
    assert result["matter"] == _card("A floor lamp") and not result["first_request"]


def test_a_card_is_written_after_each_job(data, model):
    seen, script = model
    (task,) = [t for t in cards.tasks(data, models.HAIKU) if t["key"] == f"p/{WORKERS[7]}"]
    script += [_card("A lamp"), _card("A lamp", "Chased twice")]
    row = poke.write_cards(**task["input"])
    assert row == {
        "cards": [["2026-01-01T07:00", "1\n" + _card("A lamp")], ["2026-03-01T07:00", "2\n" + _card("A lamp", "Chased twice")]]
    }
    first, second = (body["messages"][0]["content"][0]["text"] for body in seen)
    assert "Current card:\nNone" in first and "Chase it again" not in first
    assert _card("A lamp") in second and "Chase it again" in second and "Chase the shop" not in second
    assert "Sunday 01 March 2026, 07:00" in second


@pytest.mark.parametrize("broken", ["Sorry, I can't", ("max_tokens", [{"type": "text", "text": _card("Half")}])])
def test_a_broken_card_leaves_the_old_one(data, model, broken):
    """As in OpenPoke, the next job covers what was missed."""
    seen, script = model
    (task,) = [t for t in cards.tasks(data, models.HAIKU) if t["key"] == f"p/{WORKERS[7]}"]
    script += [broken, _card("A lamp")]
    assert poke.write_cards(**task["input"]) == {"cards": [["2026-03-01T07:00", "2\n" + _card("A lamp")]], "refused": 1}
    again = seen[1]["messages"][0]["content"][0]["text"]
    assert "Current card:\nNone" in again and "Chase the shop" in again and "Chase it again" in again


def test_a_failed_request_is_an_error_and_not_a_missing_card(data, model):
    seen, script = model
    script.append(Failed(httpx.Response(401, text="bad key")))
    with pytest.raises(RuntimeError, match="bad key"):
        poke.write_cards(**cards.tasks(data, models.HAIKU)[0]["input"])
    assert len(seen) == 1


def test_a_job_is_a_request_and_its_result(data, monkeypatch):
    log = fix.saved(data["p"]) + [("2026-03-01T07:02", WORKERS[7], "result", "They found it")]
    monkeypatch.setattr(fix, "saved", lambda person: log)
    needed = {t["input"]["name"]: t["input"]["work"] for t in cards.tasks(data, models.HAIKU)}
    assert set(needed) == set(WORKERS) and [len(job) for job in needed[WORKERS[7]]] == [1, 2]


def test_lists_need_every_card(data, tmp_path):
    path, needed = tmp_path / cards.FILE, cards.tasks(data, models.HAIKU)
    rows = []
    for task in needed:
        work = task["input"]["work"]
        written, covered = [], 0
        for job in work:
            covered += len(job)
            written.append([job[-1][0], f"{covered}\n" + _card("A lamp")])
        rows.append(dict(key=task["key"], print=task["print"], cards=written, used={"calls": len(work)}))
    path.parent.mkdir()
    path.write_text("".join(json.dumps(r) + "\n" for r in rows[1:]))
    with pytest.raises(ValueError, match="999 of 1000 workers have their matter cards"):
        cards.saved(path, data, models.HAIKU)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    found = cards.saved(path, data, models.HAIKU)["p"]
    assert len(found) == 1001 and found == sorted(found, key=lambda entry: entry[0])


def test_another_prompt_needs_new_cards(data, monkeypatch):
    before = {t["key"]: t["print"] for t in cards.tasks(data, models.HAIKU)}
    for name, value in (("PROMPT", "Write a poem"), ("_LONGEST", 1_000)):
        with monkeypatch.context() as patch:
            patch.setattr(cards.matter_cards, name, value)
            cards._protocol.cache_clear()
            assert not {t["print"] for t in cards.tasks(data, models.HAIKU)} & set(before.values())
        cards._protocol.cache_clear()
    assert before == {t["key"]: t["print"] for t in cards.tasks(data, models.HAIKU)}


def test_ds_short_chat_has_no_cards():
    args = ["score", "--experiment", "D", "--chat", "short", "--people", "aisha", "--list", "LRU+BM25+cards"]
    with pytest.raises(ValueError, match="short chat has no list with"):
        cli.execute(cli.parser().parse_args(args))


def test_the_whole_run_from_cards_to_scores(data, tmp_path, monkeypatch, capsys):
    """With the free stand-in, from the command line."""
    who, home = plan.group("development")[0], tmp_path / "rehearsal"
    data = {who: {**data["p"], "person": who}}
    monkeypatch.setattr(cli, "HERE", tmp_path)
    monkeypatch.setattr(cli, "cohort", lambda place, ids: data)
    monkeypatch.setenv("OVERLOAD_REHEARSAL_CACHE", "")
    run = ["--rehearse", "--people", who, "--arms", "1000", "--list", "all", "--tries", "1", "--out", str(tmp_path / "out")]
    with pytest.raises(SystemExit):
        cli.main(["run", "--cap", "100", *run])
    assert "Run `cards` for these people first" in capsys.readouterr().err
    cli.main(["cards", "--rehearse", "--people", who, "--cap", "100", "--at-once", "4"])
    assert "1,001 cards for 1,000 workers" in capsys.readouterr().out
    assert len(jobs.read(home / cards.FILE)) == 1000
    cli.main(["run", "--cap", "100", "--at-once", "4", *run])
    cli.main(["score", *run])  # nothing new is bought or needed
    shown = capsys.readouterr().out
    assert all(f"return     {name:<21}" in shown for name in ("Every name", *panels.LISTS))
    assert len(jobs.read(home / "results" / "haiku.jsonl")) == 15 and not (tmp_path / "out" / "lists.svg").exists()
