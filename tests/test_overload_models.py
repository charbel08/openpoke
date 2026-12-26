import asyncio
import json
import multiprocessing

import httpx
import pytest

from evals.overload import models
from evals.overload.models import HAIKU, OTHER, SONNET, Ledger, Line

PAGE = (
    "<conversation_history>\n" + "\n".join(f"line {n}" for n in range(34)) + "\n</conversation_history>\n\n"
    '<active_agents>\n<agent name="A" />\n</active_agents>\n\n<new_user_message>\nhello\n</new_user_message>'
)
TOOL = {"type": "function", "function": {"name": "wait", "description": "d", "parameters": {"type": "object"}}}
USAGE = {"input_tokens": 1000, "output_tokens": 100}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    made = Ledger(tmp_path / "spending.jsonl", 1.0, multiprocessing.Value("d", 0.0))
    monkeypatch.setattr(Line, "ledger", made)
    monkeypatch.setattr(Line, "rehearse", None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-a")
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-o")
    Line.reset()
    return made


def reply(monkeypatch, *responses):
    """Answer requests from this list instead of the network."""
    sent, left = [], list(responses)

    async def send(self, request, **_):
        sent.append(request)
        found = left.pop(0)
        if isinstance(found, Exception):
            raise found
        return httpx.Response(found[0], json=found[1], request=request)

    async def no_wait(_):
        pass

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(models.asyncio, "sleep", no_wait)
    return sent


def post(model=HAIKU, **more):
    async def go():
        async with models.Client() as client:
            response = await client.post(
                "https://openrouter.ai/x",
                headers={"Authorization": "x"},
                timeout=1,
                json={
                    "model": model,
                    "messages": [{"role": "system", "content": "rules"}, {"role": "user", "content": PAGE}],
                    **more,
                },
            )
            return response.json()

    return asyncio.run(go())


@pytest.mark.parametrize("same_list, marks", [(False, 3), (True, 4)])
def test_the_model_reads_every_character(monkeypatch, same_list, marks):
    monkeypatch.setattr(Line, "same_list", same_list)
    body = models.to_anthropic(
        {
            "model": HAIKU,
            "tools": [TOOL],
            "messages": [{"role": "system", "content": "rules"}, {"role": "user", "content": PAGE}],
        }
    )
    blocks = body["messages"][0]["content"]
    assert "".join(b["text"] for b in blocks) == PAGE
    assert sum("cache_control" in b for b in [*body["system"], *blocks]) == marks  # Anthropic allows four
    assert "cache_control" not in blocks[-1]
    assert body["tools"] == [{"name": "wait", "description": "d", "input_schema": {"type": "object"}}]


def test_tool_calls_survive_the_translation():
    answer = {
        "stop_reason": "tool_use",
        "content": [
            {"type": "thinking", "thinking": ""},
            {"type": "text", "text": "ok"},
            {"type": "tool_use", "id": "1", "name": "a", "input": {"x": "é"}},
            {"type": "tool_use", "id": "2", "name": "b", "input": {}},
        ],
    }
    message = models.from_anthropic(answer)["choices"][0]["message"]
    body = models.to_anthropic(
        {
            "model": HAIKU,
            "messages": [
                {"role": "user", "content": "hi"},
                message,
                {"role": "tool", "tool_call_id": "1", "content": "r1"},
                {"role": "tool", "tool_call_id": "2", "content": "r2"},
            ],
        }
    )
    assert body["messages"][1]["content"] == answer["content"][1:]
    assert [b["tool_use_id"] for b in body["messages"][2]["content"]] == ["1", "2"]


@pytest.mark.parametrize("reason", ["max_tokens", "refusal", "schema_enforcement_failed"])
def test_an_unfinished_answer_is_an_error(reason):
    with pytest.raises(RuntimeError, match=reason):
        models.from_anthropic({"stop_reason": reason, "content": []})


def test_a_summary_gets_more_room_than_a_reply():
    chat = {"model": HAIKU, "messages": [{"role": "user", "content": "hi"}]}
    tool = {"function": {"name": "a", "description": "b", "parameters": {"type": "object"}}}
    assert models.to_anthropic(chat | {"tools": [tool]})["max_tokens"] == 8_000
    assert models.to_anthropic(chat)["max_tokens"] == 32_000  # only OpenPoke's summaries have no tools
    assert models.to_anthropic(chat | {"max_tokens": 500})["max_tokens"] == 500


def test_json_is_read_from_the_last_piece_of_text():
    pieces = [{"type": "text", "text": '{"it'}, {"type": "text", "text": '{"items": []}'}]
    answer = {"stop_reason": "end_turn", "content": [{"type": "thinking", "thinking": ""}, *pieces]}
    assert models.from_anthropic(answer, as_json=True)["choices"][0]["message"]["content"] == '{"items": []}'
    assert models.from_anthropic(answer)["choices"][0]["message"]["content"] == '{"it{"items": []}'


def test_prices():
    assert models.price(HAIKU, {"input_tokens": 50_000, "output_tokens": 1000}) == pytest.approx(0.0055)
    assert models.price(
        HAIKU,
        {
            "input_tokens": 0,
            "cache_creation_input_tokens": 10_000,
            "cache_read_input_tokens": 80_000,
            "output_tokens": 0,
        },
    ) == pytest.approx(0.00205)
    assert models.price(
        HAIKU, {"input_tokens": 1000, "cache_read_input_tokens": 100_000, "output_tokens": 1000}
    ) == pytest.approx(5 * (0.0001 + 0.001 + 0.0005))
    assert models.price(SONNET, {"input_tokens": 200_000, "output_tokens": 1000}) == pytest.approx(0.41)
    assert models.price(
        SONNET, {"input_tokens": 0, "cache_read_input_tokens": 1_000_000, "output_tokens": 0}
    ) == pytest.approx(0.1)


def test_a_call_is_recorded_at_its_real_cost(ledger, monkeypatch):
    sent = reply(
        monkeypatch,
        (429, {}),
        (200, {"stop_reason": "end_turn", "usage": USAGE, "content": [{"type": "text", "text": "hi"}]}),
    )
    assert post()["choices"][0]["message"]["content"] == "hi"
    assert [str(r.url) for r in sent] == [models.ANTHROPIC] * 2
    assert sent[0].headers["x-api-key"] == "secret-a" and "authorization" not in sent[0].headers
    assert Ledger.spent(ledger.path) == pytest.approx(0.00015) == pytest.approx(ledger.total.value)
    assert Line.used["calls"] == 1 and Line.used["input"] == 1000


def test_the_second_checker_goes_to_openrouter(ledger, monkeypatch):
    sent = reply(
        monkeypatch,
        (
            200,
            {
                "choices": [{"message": {"content": "{}"}}],
                "usage": {
                    "cost": 0.002,
                    "prompt_tokens": 90,
                    "completion_tokens": 5,
                    "prompt_tokens_details": {"cached_tokens": 60},
                },
            },
        ),
    )
    post(OTHER, schema={"type": "object"}, max_tokens=24000)
    assert str(sent[0].url) == models.OPENROUTER and "x-api-key" not in sent[0].headers
    assert json.loads(sent[0].content)["messages"][1]["content"] == PAGE
    assert Ledger.spent(ledger.path) == pytest.approx(0.002) and Line.used["cached"] == 60


@pytest.mark.parametrize(
    "status, tries, free",
    [
        (400, 1, True),
        (413, 1, True),
        (429, 6, True),
        (408, 1, False),
        (409, 1, False),
        (500, 3, False),
        (504, 3, False),
        (520, 1, False),
        (524, 1, False),
        (529, 3, False),
    ],
)
def test_only_a_clear_refusal_is_free(ledger, monkeypatch, status, tries, free):
    """The provider may have charged for the others, so each try keeps its own money set aside."""
    sent = reply(monkeypatch, *[(status, {"error": "bad"})] * 6)
    with pytest.raises(RuntimeError, match=str(status)):
        post()
    rows = [json.loads(line) for line in ledger.path.read_text().splitlines()]
    most = [row["cost"] for row in rows if row.get("sent")]
    assert len(sent) == len(most) == tries and min(most) > 0.004
    assert Ledger.spent(ledger.path) == pytest.approx(0 if free else sum(most)) == pytest.approx(ledger.total.value)
    assert "secret" not in Line.failed


def test_a_lost_request_is_not_free(ledger, monkeypatch):
    reply(monkeypatch, httpx.ReadTimeout("lost"))
    with pytest.raises(httpx.ReadTimeout):
        post()
    assert Ledger.spent(ledger.path) > 0.004  # the most it could have cost


def test_a_failed_try_stays_in_the_ledger_after_a_good_one(ledger, monkeypatch):
    good = {"stop_reason": "end_turn", "usage": USAGE, "content": [{"type": "text", "text": "hi"}]}
    reply(monkeypatch, (504, {}), (200, good))
    post()
    most = json.loads(ledger.path.read_text().splitlines()[0])["cost"]
    assert Ledger.spent(ledger.path) == pytest.approx(most + 0.00015) == pytest.approx(ledger.total.value)


def test_a_new_try_needs_room_under_the_cap(ledger, monkeypatch):
    sent = reply(monkeypatch, (504, {}), (504, {}))
    ledger.total.value = 0.994  # room for one request at its highest price, not for two
    with pytest.raises(models.OverBudget):
        post(max_tokens=8_000)
    assert len(sent) == 1


def test_the_cap_holds_before_sending(ledger, monkeypatch):
    sent = reply(monkeypatch)
    ledger.total.value = 0.999
    with pytest.raises(models.OverBudget):
        post()
    assert not sent and not ledger.path.exists()


@pytest.mark.parametrize("cap", [float("nan"), float("inf"), -1, 0])
def test_invalid_budget_is_never_accepted(tmp_path, cap):
    with pytest.raises(ValueError):
        Ledger(tmp_path / "ledger", cap, multiprocessing.Value("d", 0.0))


def test_charge_above_reservation_stops_new_reservations(ledger):
    request = ledger.reserve(0.01, OTHER)
    with pytest.raises(models.ChargeExceeded):
        ledger.settle(request, 0.01, 0.02, OTHER, {})
    assert Ledger.spent(ledger.path) == 0.02
    with pytest.raises(models.OverBudget):
        ledger.reserve(0.01, OTHER)
