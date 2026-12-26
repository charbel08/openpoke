"""Execution agent log management with structured XML-style tags."""

from __future__ import annotations

import json
import re
import threading
from functools import lru_cache
from hashlib import sha256
from html import escape, unescape
from pathlib import Path
from typing import Dict, Iterator, List, Tuple
from unicodedata import normalize

from ...logging_config import logger
from ...utils.timezones import now_in_user_timezone


_DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"
_EXECUTION_LOG_DIR = _DATA_DIR / "execution_agents"


def _slugify(name: str) -> str:
    """The legacy log filename, which can be shared by several exact names."""
    slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in name.strip()).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "agent"


def _stem(name: str) -> str:
    # Slugs never contain a dot. Hash the original UTF-8 bytes, including punctuation and case.
    return f"{_slugify(name)[:32]}.{sha256(name.encode()).hexdigest()}"


def _file_key(stem: str) -> str:
    """Treat names that can alias on a case-insensitive, normalizing filesystem as ambiguous."""
    return normalize("NFD", stem).casefold()


@lru_cache(maxsize=1)
def _owners(roster_text: str) -> dict[str, str | None]:
    """Index the complete roster once, even when looking up many old logs for a shortlist."""
    names = json.loads(roster_text)
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        return {}
    owners = {}
    for name in set(names):
        owners[_file_key(_stem(name))] = name
        legacy = _file_key(_slugify(name))
        owners[legacy] = None if legacy in owners else name
    return owners


def _encode_payload(payload: str) -> str:
    """Encode payload for storage."""
    normalized = payload.replace("\r\n", "\n").replace("\r", "\n")
    collapsed = normalized.replace("\n", "\\n")
    return escape(collapsed, quote=False)


def _decode_payload(payload: str) -> str:
    """Decode payload from storage."""
    return unescape(payload).replace("\\n", "\n")


_ATTR_PATTERN = re.compile(r"(\w+)\s*=\s*\"([^\"]*)\"")


class ExecutionAgentLogStore:
    """Append-only journal for execution agents with XML-style tags."""

    def __init__(self, base_dir: Path):
        self._base_dir = base_dir
        self._locks: dict[str, threading.Lock] = {}
        self._global_lock = threading.Lock()
        self._ensure_directory()

    def _ensure_directory(self) -> None:
        try:
            self._base_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            logger.warning(f"Failed to create directory: {exc}")

    def _lock_for(self, agent_name: str) -> threading.Lock:
        """Get or create a lock for an agent."""
        with self._global_lock:
            if agent_name not in self._locks:
                self._locks[agent_name] = threading.Lock()
            return self._locks[agent_name]

    def _log_path(self, agent_name: str) -> Path:
        """Get log file path for an agent."""
        return self._base_dir / f"{_stem(agent_name)}.log"

    def _log_owners(self) -> dict[str, str | None]:
        # An eval panel or a filtered shortlist need not include all registered agents.
        try:
            return _owners((self._base_dir / "roster.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _claim(self, agent_name: str) -> Path:
        """Get an agent's log file. Copy its old log in first, if the full roster has only one possible owner for it."""
        path, old = self._log_path(agent_name), self._base_dir / f"{_slugify(agent_name)}.log"
        try:
            if old.is_file() and self._log_owners().get(_file_key(old.stem)) == agent_name:
                before = old.read_text(encoding="utf-8")
                if before and not before.endswith("\n"):
                    before += "\n"
                own = path.read_text(encoding="utf-8") if path.is_file() else ""
                if not own.startswith(before):
                    draft = path.with_suffix(".tmp")
                    draft.write_text(before + own, encoding="utf-8")
                    draft.replace(path)
        except Exception as exc:
            logger.error(f"Failed to copy an old log: {exc}")
        return path

    def claim_old_logs(self) -> None:
        """Give each old log to its agent, before a new agent with a similar name can make the owner unclear."""
        for agent_name in set(self._log_owners().values()) - {None}:
            with self._lock_for(agent_name):
                self._claim(agent_name)

    def _append(self, agent_name: str, tag: str, payload: str) -> None:
        """Append an entry with the given tag."""
        encoded = _encode_payload(str(payload))
        timestamp = now_in_user_timezone("%Y-%m-%d %H:%M:%S")
        entry = f"<{tag} timestamp=\"{timestamp}\">{encoded}</{tag}>\n"

        with self._lock_for(agent_name):
            try:
                with self._claim(agent_name).open("a", encoding="utf-8") as handle:
                    handle.write(entry)
            except Exception as exc:
                logger.error(f"Failed to append to log: {exc}")

    def _parse_line(self, line: str) -> Optional[Tuple[str, str, str]]:
        """Parse a single log line."""
        stripped = line.strip()
        if not (stripped.startswith("<") and "</" in stripped):
            return None

        open_end = stripped.find(">")
        close_start = stripped.rfind("</")
        close_end = stripped.rfind(">")

        if open_end == -1 or close_start == -1 or close_end == -1:
            return None

        open_tag_content = stripped[1:open_end]
        if " " in open_tag_content:
            tag, attr_string = open_tag_content.split(" ", 1)
        else:
            tag, attr_string = open_tag_content, ""

        closing_tag = stripped[close_start + 2 : close_end]
        if closing_tag != tag:
            return None

        attributes: Dict[str, str] = {
            match.group(1): match.group(2) for match in _ATTR_PATTERN.finditer(attr_string)
        }
        timestamp = attributes.get("timestamp", "")
        payload = _decode_payload(stripped[open_end + 1 : close_start])
        return tag, timestamp, payload

    def record_request(self, agent_name: str, instructions: str) -> None:
        """Record an incoming request from the interaction agent."""
        self._append(agent_name, "agent_request", instructions)

    def record_action(self, agent_name: str, description: str) -> None:
        """Record an agent action (tool call)."""
        self._append(agent_name, "agent_action", description)

    def record_tool_response(self, agent_name: str, tool_name: str, response: str) -> None:
        """Record the response from a tool."""
        self._append(agent_name, "tool_response", f"{tool_name}: {response}")

    def record_agent_response(self, agent_name: str, response: str) -> None:
        """Record the agent's final response."""
        self._append(agent_name, "agent_response", response)

    def iter_entries(self, agent_name: str) -> Iterator[Tuple[str, str, str]]:
        """Iterate over all log entries for an agent."""
        with self._lock_for(agent_name):
            try:
                lines = self._claim(agent_name).read_text(encoding="utf-8").splitlines()
            except FileNotFoundError:
                lines = []
            except Exception as exc:
                logger.error(f"Failed to read log: {exc}")
                lines = []

        for line in lines:
            parsed = self._parse_line(line)
            if parsed is not None:
                yield parsed

    def load_transcript(self, agent_name: str) -> str:
        """Load the full transcript for inclusion in system prompt."""
        parts: List[str] = []
        for tag, timestamp, payload in self.iter_entries(agent_name):
            escaped = escape(payload, quote=False)
            if timestamp:
                parts.append(f"<{tag} timestamp=\"{timestamp}\">{escaped}</{tag}>")
            else:
                parts.append(f"<{tag}>{escaped}</{tag}>")
        return "\n".join(parts)

    def load_recent(self, agent_name: str, limit: int = 10) -> list[tuple[str, str, str]]:
        """Load recent log entries."""
        entries = list(self.iter_entries(agent_name))
        return entries[-limit:] if entries else []

    def list_agents(self) -> list[str]:
        """List agents once across both log formats. Preserve stems for unregistered files."""
        try:
            owners = self._log_owners()
            names = {owners.get(_file_key(path.stem), path.stem) for path in self._base_dir.glob("*.log")}
            return sorted(names - {None})
        except Exception as exc:
            logger.error(f"Failed to list agents: {exc}")
            return []

    def clear_all(self) -> None:
        """Clear all execution agent logs."""
        try:
            for log_file in self._base_dir.glob("*.log"):
                log_file.unlink()
            logger.info("Cleared all execution agent logs")
        except Exception as exc:
            logger.error(f"Failed to clear execution logs: {exc}")


_execution_agent_logs = ExecutionAgentLogStore(_EXECUTION_LOG_DIR)


def get_execution_agent_logs() -> ExecutionAgentLogStore:
    """Get the singleton log store instance."""
    return _execution_agent_logs
