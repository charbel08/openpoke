"""Every paid request goes through here: OpenPoke's own, and the ones that write and check messages.

OpenPoke speaks OpenRouter's format, so each request is translated for Anthropic's API and the answer translated back.
The words the model reads stay the same. Only the second checker, which is not a Claude model, goes through OpenRouter.
A shared ledger refuses any request that could pass the spending cap.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

HAIKU, SONNET, OTHER = "claude-haiku-5-5", "claude-sonnet-5-6", "openai/gpt-5.6-luna-pro"
ANTHROPIC, OPENROUTER = "https://api.anthropic.com/v1/messages", "https://openrouter.ai/api/v1/chat/completions"
COUNT = ANTHROPIC + "/count_tokens"  # free
# Room for thinking. OpenPoke sets no limits, but Anthropic's API needs one. Poke's own answers are about 500 tokens, but
# OpenPoke's summaries of a chat with whole emails in it take 6,000 to 8,000 or more.
MAX_TOKENS, SUMMARY_TOKENS = 8_000, 32_000
VERSION = {"anthropic-version": "2023-06-01"}

# Turned away before any work was done, so free. Anthropic doesn't say whether other failed requests are, so each of
# those stays in the ledger at the most it could have cost.
REFUSED = {400, 401, 402, 403, 404, 413, 422, 429}
TRIES = {429: 6, 500: 3, 502: 3, 503: 3, 504: 3, 529: 3}  # how often to send a request that ends like this
WAITS = (2, 5, 15, 30, 60)

# Dollars per million tokens: input, cache write (5 minutes), cache read, output. Read from the price pages of Anthropic
# and OpenRouter on 25 December 2026. Haiku costs five times as much for a prompt over 100,000 tokens.
PRICES = {HAIKU: (0.10, 0.125, 0.01, 0.50), SONNET: (2.00, 2.50, 0.10, 10.00), OTHER: (0.20, 0.25, 0.02, 1.20)}


def price(model: str, usage: dict) -> float:
    fresh, written = usage["input_tokens"], usage.get("cache_creation_input_tokens") or 0
    read, rates = usage.get("cache_read_input_tokens") or 0, PRICES[model]
    long = 5 if model == HAIKU and fresh + written + read > 100_000 else 1
    return long * sum(n * rate for n, rate in zip((fresh, written, read, usage["output_tokens"]), rates)) / 1e6


def most(model: str, body: dict) -> float:
    """Conservative estimate for the ledger. Actual provider framing and rates can differ."""
    size = len(json.dumps(body, ensure_ascii=False).encode("utf-8")) + 512
    return price(model, {"input_tokens": 0, "cache_creation_input_tokens": size, "output_tokens": body["max_tokens"]})


# -- The ledger --


class OverBudget(RuntimeError):
    pass


class ChargeExceeded(RuntimeError):
    pass


class Failed(RuntimeError):
    """The provider answered with an error."""

    def __init__(self, response: httpx.Response):
        self.status, self.after = response.status_code, float(response.headers.get("retry-after") or 0)
        detail = re.sub(r"\s+", " ", response.text)[:300]
        super().__init__(f"The provider answered with an error ({self.status}): {detail}")


class Ledger:
    """One file for all spending. A request is written down at the most it could cost before it is sent, and at its real
    cost afterwards. If the computer stops in between, the higher number stands."""

    def __init__(self, path: Path, cap: float, total: Any):
        if not math.isfinite(cap) or cap <= 0:
            raise ValueError("The spending cap must be finite and positive")
        self.path, self.cap, self.total = path, cap, total  # total is shared by every process

    @staticmethod
    def spent(path: Path) -> float:
        entries: dict[str, float] = {}
        for line in path.read_text().splitlines() if path.exists() else []:
            row = json.loads(line)
            entries[row["id"]] = row["cost"]
        return sum(entries.values())

    def _write(self, row: dict) -> None:
        with self.path.open("a") as file:
            file.write(json.dumps(row) + "\n")

    def reserve(self, bound: float, model: str) -> str:
        if not math.isfinite(bound) or bound <= 0:
            raise ValueError("Invalid reservation")
        with self.total.get_lock():
            if self.total.value + bound > self.cap:
                raise OverBudget(f"${self.total.value:.2f} of ${self.cap:.2f} is spent or set aside")
            self.total.value += bound
            request = uuid.uuid4().hex[:12]
            self._write({"id": request, "model": model, "cost": bound, "sent": True})
        return request

    def settle(self, request: str, bound: float, cost: float, model: str, usage: dict) -> None:
        if not math.isfinite(cost) or cost < 0:
            raise ChargeExceeded("Invalid provider charge, reservation retained")
        with self.total.get_lock():
            self.total.value += cost - bound
            self._write({"id": request, "model": model, "cost": cost, **usage})
            if cost > bound:
                # Stop subsequent reservations in this pool, while keeping actual charges on disk.
                self.total.value = math.inf
                raise ChargeExceeded(f"Charged ${cost} against a ${bound} reservation")


# -- Translating --


def _marked(text: str) -> dict:
    return {"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}


def _pieces(text: str) -> list[dict]:
    """Cut Poke's page where repeated text ends, so that text costs a tenth the next time. Not a character is changed.

    The conversation is cut every ten lines, so a longer one can reuse a shorter one. The list is only worth marking
    when other requests show the same one.
    """
    conversation, end, rest = text.partition("</conversation_history>")
    if not end:
        return [{"type": "text", "text": text}]
    lines = conversation.splitlines(keepends=True)
    tens = ["".join(lines[n : n + 10]) for n in range(0, len(lines), 10)]
    parts = [{"type": "text", "text": ten} for ten in tens[:-1]]
    if parts:
        parts[-1] = _marked(parts[-1]["text"])
    parts.append(_marked(tens[-1] + end))
    names, end, message = rest.partition("</active_agents>")
    if end and Line.same_list:
        return [*parts, _marked(names + end), {"type": "text", "text": message}]
    return [*parts, {"type": "text", "text": rest}]


def to_anthropic(payload: dict) -> dict:
    system, messages = [], []
    for message in payload["messages"]:
        role, content = message["role"], message.get("content") or ""
        if role == "system":
            system.append(_marked(content))
            continue
        if role == "tool":
            role, blocks = "user", [{"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": content}]
        elif role == "assistant":
            blocks = [{"type": "text", "text": content}] if content.strip() else []
            blocks += [
                {
                    "type": "tool_use",
                    "id": call["id"],
                    "name": call["function"]["name"],
                    "input": json.loads(call["function"]["arguments"] or "{}"),
                }
                for call in message.get("tool_calls", [])
            ]
        else:
            blocks = _pieces(content)
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"] += blocks  # the results of one reply's tools go back together
        else:
            messages.append({"role": role, "content": blocks})
    room = payload.get("max_tokens") or (MAX_TOKENS if payload.get("tools") else SUMMARY_TOKENS)
    body = {"model": payload["model"], "max_tokens": room, "messages": messages}
    if system:
        body["system"] = system
    if payload.get("tools"):
        body["tools"] = [
            {
                "name": t["function"]["name"],
                "description": t["function"]["description"],
                "input_schema": t["function"]["parameters"],
            }
            for t in payload["tools"]
        ]
    if payload.get("schema"):
        body["output_config"] = {"format": {"type": "json_schema", "schema": payload["schema"]}}
    return body


def to_openrouter(payload: dict) -> dict:
    return {
        "model": payload["model"],
        "messages": payload["messages"],
        "max_tokens": payload["max_tokens"],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "answer", "strict": True, "schema": payload["schema"]},
        },
    }


def _openrouter_usage(usage: dict) -> dict:
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    return {
        "input_tokens": usage["prompt_tokens"] - cached,
        "cache_read_input_tokens": cached,
        "output_tokens": usage["completion_tokens"],
    }


TERMINAL_STOPS = ("refusal", "max_tokens")


class ModelStop(RuntimeError):
    """A completed model response which cannot supply a valid handoff."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"the model stopped early: {reason}")


def from_anthropic(answer: dict, as_json: bool = False) -> dict:
    if answer["stop_reason"] in TERMINAL_STOPS:
        raise ModelStop(answer["stop_reason"])
    if answer["stop_reason"] not in ("end_turn", "tool_use"):
        raise RuntimeError(f"the model stopped early: {answer['stop_reason']}")
    texts = [b["text"] for b in answer["content"] if b["type"] == "text"]
    text = "".join(texts[-1:] if as_json else texts)  # an earlier piece can hold unfinished JSON
    calls = [
        {"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b["input"])}}
        for b in answer["content"]
        if b["type"] == "tool_use"
    ]
    message = {"role": "assistant", "content": text, **({"tool_calls": calls} if calls else {})}
    return {"choices": [{"finish_reason": "tool_calls" if calls else "stop", "message": message}]}


# -- Sending --


class Line:
    """This process's connection: the ledger, what the current job has used, and a stand-in for rehearsals."""

    ledger: Optional[Ledger] = None
    rehearse: Optional[Callable[[dict], dict]] = None
    same_list = False  # whether other requests show the same list of workers
    used: dict = {}
    failed: Optional[str] = None

    @classmethod
    def reset(cls) -> None:
        cls.same_list = False
        cls.used, cls.failed = {"calls": 0, "cost": 0.0, "input": 0, "cached": 0, "output": 0}, None


def key_name(model: str) -> str:
    return "OPENROUTER_API_KEY" if model == OTHER else "ANTHROPIC_API_KEY"


def outgoing(payload: dict) -> dict:
    """Everything that is sent for this request, except the key. Saved answers count only while this stays the same."""
    if payload["model"] == OTHER and not Line.rehearse:  # the stand-in only reads Anthropic's format
        return {"url": OPENROUTER, "headers": {}, "json": to_openrouter(payload)}
    return {"url": ANTHROPIC, "headers": VERSION, "json": to_anthropic(payload)}


async def _post(client: httpx.AsyncClient, request: dict) -> dict:
    if Line.rehearse:
        return Line.rehearse(request["json"])
    key = os.environ[key_name(request["json"]["model"])]
    secret = {"authorization": f"Bearer {key}"} if request["url"] == OPENROUTER else {"x-api-key": key}
    response = await httpx.AsyncClient.send(
        client,
        client.build_request(
            "POST", request["url"], json=request["json"], timeout=600, headers={**request["headers"], **secret}
        ),
    )
    if response.is_error:
        raise Failed(response)
    return response.json()


async def _patiently(attempt: Callable) -> dict:
    """Try again when the provider is busy or broken."""
    for n in range(1, len(WAITS) + 2):
        try:
            return await attempt()
        except Failed as exc:
            if n >= TRIES.get(exc.status, 1):
                raise
            await asyncio.sleep(max(WAITS[n - 1], exc.after))


async def send(client: httpx.AsyncClient, payload: dict) -> dict:
    """One paid request, in OpenRouter's format on both sides."""
    model, request = payload["model"], outgoing(payload)
    direct, bound = request["url"] == OPENROUTER, most(model, request["json"])

    async def attempt() -> dict:
        """Each try is set aside by itself, because a failed one may have been charged."""
        entry = Line.ledger.reserve(bound, model)
        try:
            answer = await _post(client, request)
        except Failed as exc:
            if exc.status in REFUSED:
                Line.ledger.settle(entry, bound, 0.0, model, {})
            raise
        usage = _openrouter_usage(answer["usage"]) if direct else answer["usage"]
        cost = answer["usage"]["cost"] if direct else price(model, usage)
        counts = {
            "input": usage["input_tokens"]
            + (usage.get("cache_creation_input_tokens") or 0)
            + (usage.get("cache_read_input_tokens") or 0),
            "cached": usage.get("cache_read_input_tokens") or 0,
            "output": usage["output_tokens"],
        }
        Line.ledger.settle(entry, bound, cost, model, counts)
        for key, value in {"calls": 1, "cost": cost, **counts}.items():
            Line.used[key] += value
        return answer if direct else from_anthropic(answer, as_json="schema" in payload)

    try:
        return await _patiently(attempt)
    except Exception as exc:
        Line.failed = f"{type(exc).__name__}: {exc}"  # OpenPoke hides errors, so keep it for the results
        raise


class Client(httpx.AsyncClient):
    """OpenPoke sends every request through httpx.AsyncClient, so this one takes its place."""

    async def post(self, url: Any, *, json: dict, **_: Any) -> httpx.Response:
        return httpx.Response(200, json=await send(self, json), request=httpx.Request("POST", url))


def count(model: str, text: str) -> int:
    """How many tokens Claude reads in this text. Anthropic doesn't charge for counting, so the ledger isn't involved."""
    body = {"model": model, "messages": [{"role": "user", "content": text}]}

    async def go() -> dict:
        async with Client() as client:
            return await _patiently(lambda: _post(client, {"url": COUNT, "headers": VERSION, "json": body}))

    return asyncio.run(go())["input_tokens"]


def question(model: str, system: str, text: str, schema: dict, max_tokens: int = 24_000) -> dict:
    """A question of our own, to be answered as JSON that fits the schema."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": text}]
    return {"model": model, "schema": schema, "max_tokens": max_tokens, "messages": messages}


def ask(payload: dict) -> dict:
    async def go() -> dict:
        async with Client() as client:
            return await send(client, payload)

    return json.loads(asyncio.run(go())["choices"][0]["message"]["content"])
