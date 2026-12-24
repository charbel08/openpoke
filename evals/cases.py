"""Puts OpenPoke back to the moment Robin sent one of the saved messages."""

from __future__ import annotations

import json
import random
import re
import tarfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from html import escape
from pathlib import Path
from typing import Dict, FrozenSet, List, Tuple, Union

from server.agents.interaction_agent.agent import prepare_message_with_history
from server.services.conversation import get_conversation_log, get_working_memory_log
from server.services.execution import get_agent_roster, get_execution_agent_logs

DATA = Path(__file__).parent / "data"
SIZES = (10, 50, "all")
TRIES = (1, 2, 3)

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
    """The messages and workers of the long chat. OpenPoke's files go to `folder`, never to server/data."""

    def __init__(self, folder: Path):
        self._roster, self._logs = get_agent_roster(), get_execution_agent_logs()
        self._roster._roster_path, self._logs._base_dir = folder / "roster.json", folder
        get_conversation_log()._path, get_working_memory_log()._path = folder / "chat.txt", folder / "memory.txt"

        files = _saved_files()
        workers = json.loads((DATA / "workers.json").read_text())
        self.workers = tuple(w["name"] for w in workers)
        self._topics = {w["name"]: w["topics"] for w in workers}
        self._history = {w: files[f"workers/{self._logs._log_path(w).name}"].splitlines() for w in self.workers}
        self.messages = [
            Message(m["id"], m["at"], m["message"], m["topic"], tuple(m["right"]), files[f"conversations/{m['id']}.txt"])
            for m in json.loads((DATA / "messages.json").read_text())
        ]

    def set_up(self, message: Message, size: Union[int, str], attempt: int) -> List[str]:
        """Give OpenPoke this many workers, with what each had done by then. Returns their names."""

        names = self.workers_for(message, size, attempt)
        for old in self._logs._base_dir.glob("*.log"):
            old.unlink()
        for name in names:
            self._logs._log_path(name).write_text("\n".join(self._history_before(name, message.at)) + "\n")
        self._roster._roster_path.write_text(json.dumps(names))
        self._roster.load()
        return names

    def page(self, message: Message) -> str:
        """What OpenPoke would show Poke now."""

        return prepare_message_with_history(message.text, message.conversation)[0]["content"]

    def workers_for(self, message: Message, size: Union[int, str], attempt: int) -> List[str]:
        """The right workers, any the conversation names, and random others, oldest first."""

        # Workers this topic only got later would be a second right answer, so they are left out.
        later = {w for w in self.workers if message.topic in self._topics[w]} - set(message.right)
        kept = (_named_in(message.conversation, self.workers) | set(message.right)) - later
        others = [w for w in self.workers if w not in kept | later]
        random.Random(f"{message.id}/{attempt}").shuffle(others)
        if size != "all":
            others = others[: max(0, size - len(kept))]
        return [w for w in self.workers if w in kept or w in others]

    def _history_before(self, name: str, moment: str) -> List[str]:
        """What the worker had done by this moment.

        A worker created after it keeps its whole history, dated before the chat began, as if Robin had
        used OpenPoke for longer. With an empty history it would be too easy to rule out.
        """

        stamped = [(_TIMESTAMP.search(line).group(1), line) for line in self._history[name]]
        so_far = [line for stamp, line in stamped if stamp < moment]
        return so_far or [line.replace(stamp, _earlier(stamp), 1) for stamp, line in stamped]


@lru_cache
def _saved_files() -> Dict[str, str]:
    with tarfile.open(DATA / "saved_chat.tar.xz") as archive:
        return {f.name: archive.extractfile(f).read().decode() for f in archive}


@lru_cache(maxsize=None)  # a slow search, and the same for every list
def _named_in(conversation: str, workers: Tuple[str, ...]) -> FrozenSet[str]:
    return frozenset(w for w in workers if escape(w, quote=False) in conversation)


def _earlier(stamp: str) -> str:
    return str(datetime.fromisoformat(stamp) - _LONGER_THAN_THE_CHAT)
