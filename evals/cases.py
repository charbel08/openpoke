"""Reconstruct the state just before a user turn. Legacy sizes reproduce the saved study."""

from __future__ import annotations

import hashlib
import json
import random
import re
import tarfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cached_property, lru_cache
from html import escape
from pathlib import Path
from typing import Dict, FrozenSet, List, Tuple, Union
from unittest.mock import patch
from zoneinfo import ZoneInfo

from evals.labels import REUSE, load_followups
from server.agents.interaction_agent.agent import prepare_message_with_history
from server.services.conversation import get_conversation_log, get_working_memory_log
from server.services.execution import get_agent_roster, get_execution_agent_logs
from server.utils import timezones

DATA = Path(__file__).parent / "data"
LEGACY = (10, 50, "all")
STRESS = ("stress10", "stress50", "stressall")
SIZES = ("chronological", "followups", "holdout", *STRESS, *LEGACY)
TRIES = (1, 2, 3)
BASELINE_MODEL = "anthropic/claude-haiku-5.5"
Size = Union[int, str]

_TIMESTAMP = re.compile(r'timestamp="([^"]+)"')
_LONGER_THAN_THE_CHAT = timedelta(weeks=22)  # whole weeks, so a Monday stays a Monday


@dataclass(frozen=True)
class Message:
    id: str
    at: str
    text: str
    topic: str
    right: Tuple[str, ...]  # empty when Robin starts a new topic
    conversation: str


class SavedChat:
    """Each process reuses the server's singletons, with the replay files in a temporary directory."""

    def __init__(self, folder: Path):
        self._roster, self._logs = get_agent_roster(), get_execution_agent_logs()
        self._roster._roster_path, self._logs._base_dir = folder / "roster.json", folder
        get_conversation_log()._path, get_working_memory_log()._path = folder / "chat.txt", folder / "memory.txt"

        files = _saved_files()
        workers = json.loads((DATA / "workers.json").read_text())
        self.workers = tuple(w["name"] for w in workers)
        self._topics = {w["name"]: w["topics"] for w in workers}
        self._history = {w: files[f"workers/{self._logs._log_path(w).name}"].splitlines() for w in self.workers}
        self._first = {w: _stamp(lines[0]) for w, lines in self._history.items()}
        self.messages = [
            Message(m["id"], m["at"], m["message"], m["topic"], tuple(m["right"]), files[f"conversations/{m['id']}.txt"])
            for m in json.loads((DATA / "messages.json").read_text())
        ]

    @cached_property
    def followups(self) -> List[Message]:
        return [Message(m["id"], m["at"], m["message"], m["topic"], tuple(m["right"]), m["conversation"])
                for m in load_followups(_saved_files())]

    @cached_property
    def _holdout(self):
        """An independent snapshot. Each probe starts from exactly this same state."""
        snapshot = json.loads((DATA / "holdout.json").read_text())
        messages = [Message(m["id"], snapshot["at"], m["message"], m["topic"], tuple(m["right"]),
                            snapshot["conversation"]) for m in snapshot["messages"]]
        logs = {w["name"]: [f'<agent_request timestamp="{w["at"]}">{escape(w["request"], quote=False)}</agent_request>']
                for w in snapshot["workers"]}
        return messages, logs

    def messages_for(self, size: Size) -> List[Message]:
        if size == "holdout":
            return self._holdout[0]
        if size == "followups":
            return self.followups
        if size in STRESS:  # compare exactly the same turns at 10, 50 and all
            return [m for m in self.messages if len(self._prior(m.at)) >= 50]
        if size == "chronological" or size in LEGACY:
            return self.messages
        raise ValueError(f"Unknown replay: {size}")

    @staticmethod
    @contextmanager
    def clock(message: Message):
        """Freeze OpenPoke's user clock. Network timeouts and elapsed time still use real time."""
        instant = datetime.fromisoformat(message.at).replace(tzinfo=ZoneInfo("America/New_York"))

        class ReplayTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

        with patch.object(timezones, "datetime", ReplayTime), \
             patch.object(timezones, "resolve_user_timezone", return_value=instant.tzinfo):
            yield

    def set_up(self, message: Message, size: Size, attempt: int) -> List[str]:
        """Reset all per-turn files, including any writes by the preceding try in this process."""
        names = self.workers_for(message, size, attempt)
        get_conversation_log()._path.write_text("")
        get_working_memory_log().clear()
        for old in self._logs._base_dir.glob("*.log"):
            old.unlink()
        for name in names:
            history = self._history_before(name, message.at, size)
            self._logs._log_path(name).write_text("\n".join(history) + "\n")
        self._roster._roster_path.write_text(json.dumps(names))
        self._roster.load()
        return names

    def page(self, message: Message) -> str:
        with self.clock(message):
            return prepare_message_with_history(message.text, message.conversation)[0]["content"]

    def _prior(self, moment: str) -> List[str]:
        return [w for w in self.workers if self._first[w] < moment]

    def workers_for(self, message: Message, size: Size = "chronological", attempt: int = 1) -> List[str]:
        """Chronological membership never consults the topic, expected answers or conversation."""
        if size == "holdout":
            return [w for w, lines in self._holdout[1].items() if _stamp(lines[0]) < message.at]
        if size in LEGACY:
            return self._legacy_workers(message, size, attempt)
        if size in ("chronological", "followups", *STRESS):
            return self._prior(message.at)
        raise ValueError(f"Unknown replay: {size}")

    def candidates(self, message: Message, size: Size, attempt: int) -> List[str]:
        """Stress changes visibility only. Tools always keep the full chronological roster."""
        prior = self.workers_for(message, size, attempt)
        if size not in ("stress10", "stress50"):
            return prior
        if len(prior) < 50:
            raise ValueError(f"Invalid stress case: {size} for {message.id}")

        # Controlled stress only. Pin the owners, then sample nested distractors without
        # preferring workers mentioned in the conversation. Restore creation order.
        kept = set(message.right).union(REUSE.get(message.id, ()))
        others = [w for w in prior if w not in kept]
        random.Random(f"{message.id}/{attempt}").shuffle(others)
        kept.update(others[:int(size.removeprefix("stress")) - len(kept)])
        return [w for w in prior if w in kept]

    def _legacy_workers(self, message: Message, size: Size, attempt: int) -> List[str]:
        """Reproduce the original 1,062 answers only. Uses future topic assignments."""
        later = {w for w in self.workers if message.topic in self._topics[w]} - set(message.right)
        kept = (_named_in(message.conversation, self.workers) | set(message.right)) - later
        others = [w for w in self.workers if w not in kept | later]
        random.Random(f"{message.id}/{attempt}").shuffle(others)
        if size != "all":
            others = others[: max(0, size - len(kept))]
        return [w for w in self.workers if w in kept or w in others]

    def _history_before(self, name: str, moment: str, size: Size) -> List[str]:
        lines = self._holdout[1][name] if size == "holdout" else self._history[name]
        if size in LEGACY and self._first[name] >= moment:
            return [line.replace(_stamp(line), _earlier(_stamp(line)), 1) for line in lines]
        return [line for line in lines if _stamp(line) < moment]

    @lru_cache(maxsize=None)
    def fingerprint(self, size: Size) -> str:
        """Identifies what Poke was given in this replay: messages, conversations, workers and their logs.

        Saved answers can be scored for as long as this stays the same. Code and labels are left out on
        purpose, because marks are always worked out again from the answers.
        """
        logs = self._holdout[1] if size == "holdout" else self._history
        digest = hashlib.sha256(json.dumps(logs, sort_keys=True).encode())
        for m in self.messages_for(size):
            tries = [(self.workers_for(m, size, attempt), self.candidates(m, size, attempt)) for attempt in TRIES]
            existing = sorted({name for names, _ in tries for name in names})
            cutoffs = [(name, len(self._history_before(name, m.at, size))) for name in existing]
            digest.update(json.dumps([m.id, m.at, m.text, m.conversation, tries, cutoffs]).encode())
        return digest.hexdigest()[:16]

    def requests_for(self, message: Message, size: Size = "chronological", attempt: int = 1):
        """Use the same log cutoff and decoding as the disk replay. Never index tool results."""
        requests = {}
        for name in self.workers_for(message, size, attempt):
            entries = (self._logs._parse_line(line) for line in self._history_before(name, message.at, size)
                       if line.startswith("<agent_request "))
            requests[name] = [(stamp, body) for _, stamp, body in entries]
        return requests


@lru_cache
def _saved_files() -> Dict[str, str]:
    with tarfile.open(DATA / "saved_chat.tar.xz") as archive:
        return {f.name: archive.extractfile(f).read().decode() for f in archive}


@lru_cache(maxsize=None)
def _stamp(line: str) -> str:
    return _TIMESTAMP.search(line).group(1)


@lru_cache(maxsize=None)
def _named_in(conversation: str, workers: Tuple[str, ...]) -> FrozenSet[str]:
    return frozenset(w for w in workers if escape(w, quote=False) in conversation)


def _earlier(stamp: str) -> str:
    return str(datetime.fromisoformat(stamp) - _LONGER_THAN_THE_CHAT)
