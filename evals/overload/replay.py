"""Experiment D. Play one continuous chat, keeping the exact episodes and summary boundaries for later probes."""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime
from html import escape
from itertools import groupby
from pathlib import Path
from unittest.mock import patch

from evals.overload import poke
from evals.overload.memory import ENTRY
from evals.overload.jobs import fingerprint
from evals.overload.models import Line
from server.config import get_settings
from server.services.conversation import get_conversation_log, get_working_memory_log
from server.services.conversation.summarization.state import SummaryState
from server.services.conversation.summarization.summarizer import _collect_entries
from server.services.execution import get_agent_roster


def settings() -> tuple[int, int]:
    return poke.SUMMARY_EVERY, max(0, get_settings().conversation_summary_tail_size)


def _validate(turns: list[dict]) -> None:
    if not turns or settings()[0] <= 0:
        raise ValueError("Need a conversation with summarization enabled")
    times = [datetime.fromisoformat(t[key]) for t in turns for key in ("at", "back_at")]
    if times != sorted(times):
        raise ValueError("The chat goes back in time")
    seen, previous = set(), None
    for t in turns:
        if t["topic"] in seen and t["topic"] != previous:
            raise ValueError("Each topic must be one contiguous episode")
        previous = t["topic"]
        seen.add(previous)


@contextmanager
def _journal(checkpoint: str | None, identity: str):
    """Commit only complete user/report pairs. A partial final write cannot commit a half turn.

    The job runner holds the ledger lock. A chain of fingerprints binds this prefix to the script, model,
    settings and code signature, and detects changed, reordered or missing records.
    """
    rows = []
    if checkpoint is None:
        yield rows, rows.append
        return
    path = Path(checkpoint)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as file:
        file.seek(0)
        while line := file.readline():
            if not line.endswith(b"\n"):
                file.truncate(file.tell() - len(line))
                break
            row = json.loads(line)
            saved = row.pop("print")
            identity = fingerprint(identity, row)
            if saved != identity:
                raise ValueError("Replay checkpoint is damaged or from a different run")
            rows.append(row)

        def save(row):
            nonlocal identity
            identity = fingerprint(identity, row)
            file.write((json.dumps({**row, "print": identity}, ensure_ascii=False) + "\n").encode())
            file.flush()
            rows.append(row)

        yield rows, save


def _turn(turn: dict, failed: list) -> dict:
    """As in poke.play, a scripted report comes back from the first real dispatch, never a planned worker."""
    gave = []

    def send(text, at, source):
        prior = get_agent_roster().get_agents()
        runtime, _ = poke._turn(text, at, None, from_worker=source == "report")
        if failed:
            Line.failed = f"{type(failed[0]).__name__}: {failed[0]}"
            raise failed[0]
        if runtime.shown != [name or "agent" for name in prior]:
            raise RuntimeError("Poke did not see exactly the workers registered so far")
        grouped = {}
        for dispatch in runtime.workers.given:
            grouped.setdefault(dispatch["name"], []).append(dispatch["instructions"])
        if grouped or source == "user":
            gave.append(
                {
                    "source": source,
                    "at": at,
                    "text": text,
                    "names": list(grouped),
                    "instructions": ["\n".join(group) for group in grouped.values()],
                }
            )

    send(turn["text"], turn["at"], "user")
    worker = next((n for n in gave[0]["names"] if n.strip()), None)
    reports = 0
    if worker and turn["report"]:
        send(f"[SUCCESS] {worker}: {turn['report']}", turn["back_at"], "report")
        reports = 1
    return {"topic": turn["topic"], "gave": gave, "reports": reports}


def _state(summaries: list[dict]) -> SummaryState:
    # Native log indices count entries, including waits and replies. They are not topic numbers or rendered lines.
    last = summaries[-1] if summaries else {"cutoff": -1, "summary": ""}
    tail = _collect_entries(get_conversation_log())[last["cutoff"] + 1 :]
    return SummaryState(last["summary"], last["cutoff"], unsummarized_entries=tail)


def _finish(rows: list[dict], summaries: list[dict]) -> dict:
    memory = get_working_memory_log()
    state = memory.load_summary_state()
    conversation = poke._Poke()._load_conversation_transcript()
    episodes, start = {}, 0
    entries = _collect_entries(get_conversation_log())
    for row in rows:
        episode = episodes.setdefault(row["topic"], {"start": start, "reports": 0, "skipped": 0, "gave": []})
        start += row["log"].count("\n")
        episode["end"] = start - 1
        episode["reports"] += row["reports"]
        episode["skipped"] += row.get("skipped", 0)
        episode["gave"].extend(row["gave"])
    if start != len(entries):
        raise RuntimeError("Lost an entry in the conversation log")
    for episode in episodes.values():
        raw = entries[episode["start"] : episode["end"] + 1]
        episode["raw"] = memory.render_transcript(SummaryState(unsummarized_entries=raw))
    return {
        "workers": get_agent_roster().get_agents(),
        "conversation": conversation,
        "summary": state.summary_text,
        "cutoff": state.last_index,
        "summaries": summaries,
        "episodes": episodes,
    }


def _skip(previous: dict, topic: str) -> bool:
    # The next user turn answers the worker's question or approves its draft. No report means no reply.
    return previous["topic"] == topic and not previous["reports"]


def play(turns: list[dict], checkpoint: str | None = None, signature: str = "") -> dict:
    """One job per person. Resume with the prior roster, append-only chat log and exact working memory.

    Execution agents are stand-ins. Their private instruction files are never read by the front agent.
    Each checkpoint stores the delta since the previous turn, including any summaries written by the scheduler.
    Skipped follow-ups have an empty delta so the checkpoint always advances by one scripted turn.
    """
    _validate(turns)
    config = get_settings()
    threshold, tail = settings()
    identity = fingerprint(
        signature, turns, settings(), config.interaction_agent_model, config.summarizer_model, bool(Line.rehearse)
    )
    with _journal(checkpoint, identity) as (rows, save):
        for previous, row in zip(rows, rows[1:]):
            if _skip(previous, row["topic"]) != bool(row.get("skipped")):
                raise ValueError("Replay checkpoint contains a follow-up inconsistent with the worker report")
        names = dict.fromkeys(n for row in rows for g in row["gave"] for n in g["names"])
        summaries = [s for row in rows for s in row["summaries"]]
        with poke._world(list(names), summaries=True), poke._summaries_must_work() as failed:
            path = get_conversation_log()._path
            path.write_text("".join(row["log"] for row in rows), encoding="utf-8")
            memory = get_working_memory_log()
            write = memory.write_summary_state
            if rows:
                write(_state(summaries))

            def record(state):
                write(state)
                saved = memory.load_summary_state()  # The native file codec normalizes newlines.
                summaries.append({"cutoff": saved.last_index, "summary": saved.summary_text})

            count = sum(row["log"].count("\n") for row in rows)
            with patch.object(memory, "write_summary_state", record), path.open("rb") as log:
                log.seek(0, 2)
                for turn in turns[len(rows) :]:
                    if rows and _skip(rows[-1], turn["topic"]):
                        save(
                            {"topic": turn["topic"], "gave": [], "reports": 0, "skipped": 1, "log": "", "summaries": []}
                        )
                        continue
                    before = len(summaries)
                    row = _turn(turn, failed)
                    names.update(dict.fromkeys(n for g in row["gave"] for n in g["names"]))
                    if list(names) != get_agent_roster().get_agents():
                        raise RuntimeError("Worker registry disagrees with the recorded dispatches")
                    delta = log.read().decode()
                    count += delta.count("\n")
                    for i, summary in enumerate(summaries[before:], before + 1):
                        if summary["cutoff"] != i * threshold - 1 or not summary["summary"].strip():
                            raise RuntimeError("Incomplete summary chain")
                    if count - len(summaries) * threshold >= threshold + tail:
                        raise RuntimeError("A due summary was skipped")
                    save({**row, "log": delta, "summaries": summaries[before:]})
            chat = _finish(rows, summaries)
            validate(chat, turns)
            return chat


def _audit_episode(episode: dict, script: list[dict], start: int) -> list[str]:
    entries = list(ENTRY.finditer(episode["raw"]))
    rendered = [entry[0].rstrip("\n") for entry in entries]
    if not entries or "\n".join(rendered) != episode["raw"]:
        raise ValueError("invalid raw conversation entries")
    if (episode["start"], episode["end"]) != (start, start + len(entries) - 1):
        raise ValueError("missing or overlapping conversation entries")

    # A worker can receive more instructions after reporting. Only an actual dispatch from a user
    # turn triggers the scripted report. Check the recorded messages against that exact worker.
    gave = iter(episode["gave"])
    handoff = next(gave, None)
    expected = []
    reports = skipped = 0
    for i, turn in enumerate(script):
        if reports < i:  # an earlier scripted turn had no report to reply to
            skipped += 1
            continue
        if not handoff or handoff["source"] != "user" or (handoff["at"], handoff["text"]) != (turn["at"], turn["text"]):
            raise ValueError("missing user turn or wrong script")
        expected.append(("user_message", turn["at"], turn["text"]))
        worker = next((n for n in handoff["names"] if n.strip()), None)
        handoff = next(gave, None)
        if worker and turn["report"]:
            message = f"[SUCCESS] {worker}: {turn['report']}"
            expected.append(("agent_message", turn["back_at"], message))
            reports += 1
            if handoff and handoff["source"] == "report":
                if not handoff["names"] or (handoff["at"], handoff["text"]) != (turn["back_at"], message):
                    raise ValueError("wrong report dispatch")
                handoff = next(gave, None)
    if episode.get("skipped", 0) != skipped:
        raise ValueError("wrong count of follow-ups skipped for missing reports")
    if handoff is not None or episode["reports"] != reports:
        raise ValueError("unexpected dispatch or wrong report count")
    actual = [(e[1], e[2], e[3]) for e in entries if e[1] in ("user_message", "agent_message")]
    scripted = [
        (
            kind,
            datetime.fromisoformat(at).isoformat(" ", "seconds"),
            escape(text.replace("\r\n", "\n").replace("\r", "\n").replace("\\n", "\n"), quote=False),
        )
        for kind, at, text in expected
    ]
    if actual != scripted:
        raise ValueError("missing, changed or out-of-order user/worker messages")
    return rendered


def validate(chat: dict, turns: list[dict]) -> None:
    """Recheck a saved replay offline, including every request, report, compaction boundary and visible tail."""
    _validate(turns)
    episodes = chat["episodes"]
    if set(episodes) != {t["topic"] for t in turns}:
        raise ValueError("Expected an episode for every scripted topic")
    entries, names = [], {}
    for topic, script in groupby(turns, key=lambda t: t["topic"]):
        episode = episodes[topic]
        try:
            entries.extend(_audit_episode(episode, list(script), len(entries)))
            for g in episode["gave"]:
                if len(g["names"]) != len(g["instructions"]):
                    raise ValueError("missing dispatch instructions")
                names.update(dict.fromkeys(g["names"]))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"Incomplete replay at {topic}: {exc}") from exc
    if list(names) != chat["workers"]:
        raise ValueError("The replay registry does not match the dispatches")
    threshold, tail = settings()
    count = max(0, (len(entries) - tail) // threshold)
    summaries = chat["summaries"]
    if len(summaries) != count or any(
        s["cutoff"] != n * threshold - 1 or not s["summary"].strip() for n, s in enumerate(summaries, 1)
    ):
        raise ValueError("A summary is missing or has the wrong cutoff")
    last = summaries[-1]["summary"] if summaries else ""
    consumed = count * threshold
    summary = [f"<conversation_summary>{escape(last.strip(), quote=False)}</conversation_summary>"] if last else []
    if (
        chat["cutoff"] != consumed - 1
        or chat["summary"] != last
        or chat["conversation"] != "\n".join(summary + entries[consumed:])
    ):
        raise ValueError("Frozen history differs from the final summary and raw tail")
