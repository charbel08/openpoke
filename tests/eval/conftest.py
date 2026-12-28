"""What the eval tests share. No test calls a real model: `model` answers from a script."""

import multiprocessing

import httpx
import pytest

from evals.overload import poke
from evals.overload.models import HAIKU, Ledger, Line


def _chat(*entries):
    return "\n".join(f'<{tag} timestamp="{at}:00">{text}</{tag}>' for tag, at, text in entries)


@pytest.fixture
def data():
    """One person, a thousand workers from last year. The last two sent drafts in the chat.
    Worker 7 was asked about a lamp."""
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


@pytest.fixture
def model(tmp_path, monkeypatch):
    """Answers from a list of tool calls, and keeps what it was shown."""
    seen, script = [], []

    def answer(body):
        seen.append(body)
        calls = script.pop(0) if len(script) > 1 else script[0]
        calls = calls(body) if callable(calls) else calls
        blocks = [
            {"type": "tool_use", "id": f"{len(seen)}-{n}", "name": name, "input": values}
            for n, (name, values) in enumerate(calls)
        ]
        return {
            "stop_reason": "tool_use" if blocks else "end_turn",
            "content": blocks if body.get("tools") else [{"type": "text", "text": "Summary."}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }

    monkeypatch.setattr(httpx, "AsyncClient", httpx.AsyncClient)  # put back what poke.use replaces
    poke.use(HAIKU)
    monkeypatch.setattr(Line, "ledger", Ledger(tmp_path / "s.jsonl", 100.0, multiprocessing.Value("d", 0.0)))
    monkeypatch.setattr(Line, "rehearse", staticmethod(answer))
    Line.reset()
    return seen, script
