"""Offline card generation, resumption and scoring must agree on which jobs completed."""

import json

import httpx
import pytest

from evals.overload import __main__ as cli, cards, jobs, models, rehearse
from server.openrouter_client import client
from server.services.execution import matter_cards

FIRST, SECOND = "2027-01-01T09:00", "2027-01-01T09:05"
CARD = "Matter: Dining table\nPeople: Vista\nStatus: Ordered\nAlso: furniture"


@pytest.fixture
def data():
    return {
        "ellen": {
            "conversation": "",
            "requests": {"Table": [[FIRST, "Order it"], [SECOND, "Chase it"]], "Lamp": [[FIRST, "Find a lamp"]]},
        }
    }


def _reply(body):
    return {
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": CARD}],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def _one_failure(body):
    if body["messages"][0]["content"][0]["text"].startswith("Worker: Lamp\n"):
        raise models.Failed(httpx.Response(401, text="bad key"))
    return _reply(body)


def test_a_partial_run_exits_unsuccessfully_and_resumes_only_the_failed_worker(data, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "HERE", tmp_path)
    monkeypatch.setattr(cli, "cohort", lambda home, ids: data)
    monkeypatch.setattr(rehearse, "answer", _one_failure)
    args = ["cards", "--rehearse", "--people", "ellen", "--at-once", "1", "--cap", "1"]
    path = tmp_path / "rehearsal" / cards.FILE
    with pytest.raises(SystemExit) as failed:
        cli.main(args)
    assert failed.value.code == 2 and "1 of 2 workers" in capsys.readouterr().err
    with pytest.raises(ValueError, match="1 of 2 workers"):
        cards.saved(path, data, models.HAIKU)
    monkeypatch.setattr(rehearse, "answer", _reply)
    cli.main(args)
    assert len(cards.saved(path, data, models.HAIKU)["ellen"]) == 3
    rows = jobs.read(path)
    assert [r["key"] for r in rows].count("ellen/Table") == 1
    assert len(rows) == 3 and sum("error" in r for r in rows) == 1


def test_card_keys_include_acceptance_and_request_settings_but_ignore_prices(data, monkeypatch):
    def keys():
        return {t["print"] for t in cards.tasks(data, models.HAIKU)}

    before = keys()
    for target, field, value in (
        (matter_cards, "_CARD", 35),
        (matter_cards, "_when", lambda timestamp: timestamp),
        (client, "_build_messages", lambda messages, system: messages),
        (models, "SUMMARY_TOKENS", 64),
        (models, "VERSION", {"anthropic-version": "other"}),
        (models, "ANTHROPIC", "https://example.invalid"),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(target, field, value)
            assert keys().isdisjoint(before)
    monkeypatch.setitem(models.PRICES, models.HAIKU, (1, 2, 3, 4))
    assert keys() == before


def test_card_cache_requires_completed_calls_and_the_right_job_boundary(data, tmp_path):
    tasks = cards.tasks(data, models.HAIKU)
    rows = {
        t["key"]: dict(key=t["key"], print=t["print"], cards=[], refused=1, used={"calls": 1})
        for t in tasks
    }
    table = rows["ellen/Table"]
    table.update(used={"calls": 2}, cards=[[SECOND, "2\n" + CARD]])
    path = tmp_path / "cards.jsonl"

    def read():
        path.write_text("".join(json.dumps(row) + "\n" for row in rows.values()))
        return cards.saved(path, data, models.HAIKU)

    # A legitimate refusal can leave a gap, and the next card then covers both jobs.
    assert read()["ellen"] == [(SECOND, "Table", "card", "2\n" + CARD)]
    table["cards"][0][0] = FIRST
    with pytest.raises(ValueError, match="timeline"):
        read()
    table["cards"][0][0] = SECOND
    for bad in ("Matter: partial", "extra text\n" + CARD):
        table["cards"][0][1] = "2\n" + bad
        with pytest.raises(ValueError, match="Invalid saved matter card for ellen/Table"):
            read()
    table["cards"][0][1] = "2\n" + CARD
    rows["ellen/Lamp"]["used"]["calls"] = 0
    with pytest.raises(ValueError, match="Incomplete matter card"):
        read()
