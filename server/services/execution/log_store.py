"""Execution agent log management with structured XML-style tags."""

from __future__ import annotations

import fcntl
import json
import os
import re
import threading
from contextlib import ExitStack, contextmanager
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
_PENDING = ".legacy-pending.json"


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
    """Map exact filenames and unambiguous legacy filenames using the complete roster."""
    names = json.loads(roster_text)
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        return {}
    owners = {}
    for name in set(names):
        owners[_file_key(_stem(name))] = name
        legacy = _file_key(_slugify(name))
        owners[legacy] = None if legacy in owners else name
    return owners


@contextmanager
def _directory_lock(directory: Path, mode: int):
    """Lock a stable inode across processes, including while replacing a log or clearing the store."""
    fd = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(fd, mode)
        yield
    finally:
        os.close(fd)


def _atomic_write(path: Path, text: str) -> None:
    """The caller holds the exclusive directory lock."""
    draft = path.with_suffix(".tmp")
    try:
        draft.write_text(text, encoding="utf-8")
        draft.replace(path)
    finally:
        draft.unlink(missing_ok=True)


def _legacy_path(directory: Path, name: str) -> Path:
    return directory / f"{_slugify(name)}.log"


def _read_if_present(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _snapshot(directory: Path) -> dict[str, int]:
    """Freeze each unique owner and byte count so retries can't import later legacy appends."""
    legacy = [p for p in directory.glob("*.log") if "." not in p.stem]
    if not legacy:
        return {}
    try:
        owners = _owners(_read_if_present(directory / "roster.json") or "[]")
    except ValueError as exc:
        logger.error(f"Cannot identify old logs from the roster: {exc}")
        return {}
    pending = {}
    for path in legacy:
        name = owners.get(_file_key(path.stem))
        if name is not None:
            # On a case-sensitive disk a normalized match alone need not be the worker's file.
            try:
                pending[name] = _legacy_path(directory, name).stat().st_size
            except FileNotFoundError:
                continue
    return pending


def before_registration(directory: Path) -> None:
    """Protect ownership if startup couldn't write the snapshot, or a roster is used without startup."""
    state = directory / _PENDING
    if not state.exists():
        with _directory_lock(directory, fcntl.LOCK_EX):
            if not state.exists():
                _atomic_write(state, json.dumps(_snapshot(directory)))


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
        self._initialized_dir: Path | None = None
        self._pending: dict[str, int] = {}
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

    def _with_legacy(self, agent_name: str, size: int, own: str) -> str:
        """A retry can find a copy that finished before the migration state was updated."""
        data = _legacy_path(self._base_dir, agent_name).read_bytes()[:size]
        before = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        if before and not before.endswith("\n"):
            before += "\n"
        return own if own.startswith(before) else before + own

    def claim_old_logs(self) -> None:
        """Save the initial owners before copying. An empty record means migration is complete."""
        try:
            with _directory_lock(self._base_dir, fcntl.LOCK_EX):
                self._pending = self._migrate()
        except (OSError, ValueError) as exc:
            # Never rebuild a damaged record from a roster that may have changed since upgrade.
            logger.error(f"Cannot load legacy log ownership, leaving old logs untouched: {exc}")
            self._pending = {}
        self._initialized_dir = self._base_dir

    def _pending_owners(self) -> dict[str, int]:
        """Another server may have completed migration or cleared a log we still have pending."""
        if not self._pending:
            return {}
        state = self._base_dir / _PENDING
        try:
            saved = json.loads(state.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return self._pending  # A read-only startup couldn't write a snapshot.
        if not isinstance(saved, dict):
            return {}
        return {name: size for name, size in self._pending.items() if saved.get(name) == size}

    def _migrate(self) -> dict[str, int]:
        state = self._base_dir / _PENDING
        if state.exists():
            pending = json.loads(state.read_text(encoding="utf-8"))
            if not isinstance(pending, dict) or any(type(n) is not int or n < 0 for n in pending.values()):
                raise ValueError("Invalid legacy log ownership record")
        else:
            pending = _snapshot(self._base_dir)
            try:
                _atomic_write(state, json.dumps(pending))
            except OSError as exc:
                # Original logs stay readable. Registration must persist the snapshot before adding names.
                logger.error(f"Failed to save legacy log ownership: {exc}")
                return pending

        failed = {}
        for name, size in pending.items():
            try:
                path = self._log_path(name)
                own = _read_if_present(path)
                combined = self._with_legacy(name, size, own)
                if combined != own:
                    _atomic_write(path, combined)
            except (OSError, UnicodeError) as exc:
                logger.error(f"Failed to migrate an old log: {exc}")
                failed[name] = size
        if failed != pending:
            try:
                _atomic_write(state, json.dumps(failed))
            except OSError as exc:
                logger.error(f"Failed to record migration progress: {exc}")
        return failed

    def _append(self, agent_name: str, tag: str, payload: str, snapshot: os.stat_result | None = None) -> None:
        """Append an entry with the given tag."""
        encoded = _encode_payload(str(payload))
        timestamp = now_in_user_timezone("%Y-%m-%d %H:%M:%S")
        entry = f"<{tag} timestamp=\"{timestamp}\">{encoded}</{tag}>\n"

        try:
            mode = fcntl.LOCK_EX if snapshot is not None else fcntl.LOCK_SH
            with self._lock_for(agent_name), _directory_lock(self._base_dir, mode):
                path = self._log_path(agent_name)
                if snapshot is not None:
                    try:
                        current = path.stat()
                    except FileNotFoundError:
                        return  # History was cleared during the model call.
                    if not os.path.samestat(snapshot, current) or snapshot.st_size != current.st_size:
                        return  # Replaced log, newer card, or new work to include on the next refresh.
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(entry)
        except Exception as exc:
            logger.error(f"Failed to append to log: {exc}")

    def _parse_line(self, line: str) -> Tuple[str, str, str] | None:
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

    @contextmanager
    def card_snapshot(self, agent_name: str) -> Iterator[os.stat_result | None]:
        """Pin the log's inode until the writer returns, even if history is cleared and the name reused.

        The journal is append-only, so its size distinguishes revisions of the same inode. No lock
        is held during the model call. A pending legacy owner may not yet have an exact log.
        """
        if self._initialized_dir != self._base_dir:
            self.claim_old_logs()
        path = self._log_path(agent_name)
        with ExitStack() as files:
            snapshot = None
            with _directory_lock(self._base_dir, fcntl.LOCK_EX):
                if path.exists() or (
                    agent_name in self._pending_owners() and _legacy_path(self._base_dir, agent_name).is_file()
                ):
                    held = files.enter_context(path.open("ab"))
                    snapshot = os.fstat(held.fileno())
            yield snapshot

    def record_matter_card(self, agent_name: str, card: str, covered: int, snapshot: os.stat_result) -> None:
        """Advance coverage only if the journal still matches the one we summarized."""
        self._append(agent_name, "matter_card", f"{covered}\n{card}", snapshot)

    def iter_entries(self, agent_name: str) -> Iterator[Tuple[str, str, str]]:
        """Iterate over all log entries for an agent."""
        with self._lock_for(agent_name):
            text = ""
            try:
                if self._initialized_dir != self._base_dir:
                    self.claim_old_logs()  # Standalone stores don't get the server startup hook.
                if agent_name in self._pending:
                    with _directory_lock(self._base_dir, fcntl.LOCK_SH):
                        text = _read_if_present(self._log_path(agent_name))
                        size = self._pending_owners().get(agent_name)
                        if size is not None:
                            text = self._with_legacy(agent_name, size, text)
                else:
                    text = _read_if_present(self._log_path(agent_name))
            except Exception as exc:
                logger.error(f"Failed to read log: {exc}")

        for line in text.splitlines():
            parsed = self._parse_line(line)
            if parsed is not None:
                yield parsed

    def load_transcript(self, agent_name: str) -> str:
        """Load the full transcript for inclusion in system prompt."""
        parts: List[str] = []
        for tag, timestamp, payload in self.iter_entries(agent_name):
            if tag == "matter_card":
                continue  # written for Poke, and the agent has the full history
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
        """List exact logs and pending owners. An unclaimed legacy stem is never an agent name."""
        try:
            if self._initialized_dir != self._base_dir:
                self.claim_old_logs()
            owners = self._log_owners()
            names = {
                owners.get(_file_key(path.stem), path.stem)
                for path in self._base_dir.glob("*.log")
                if "." in path.stem
            }
            names.update(name for name in self._pending_owners() if _legacy_path(self._base_dir, name).is_file())
            return sorted(names - {None})
        except Exception as exc:
            logger.error(f"Failed to list agents: {exc}")
            return []

    def clear_all(self) -> None:
        """Clear all execution agent logs. If one can't be deleted, clear the others before raising its error."""
        self._ensure_directory()
        failed = None
        legacy_remains = False
        with _directory_lock(self._base_dir, fcntl.LOCK_EX):
            drafts = [
                draft
                for draft in self._base_dir.glob("*.tmp")
                if re.search(r"\.[0-9a-f]{64}$", draft.stem) or draft.stem == Path(_PENDING).stem
            ]
            for path in [*self._base_dir.glob("*.log"), *drafts]:
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    failed = exc
                    if path.suffix == ".log" and "." not in path.stem:
                        legacy_remains = True
            self._pending.clear()
            state = self._base_dir / _PENDING
            if legacy_remains:
                # Mark migration complete before another process can read the still-current roster.
                _atomic_write(state, "{}")
            else:
                state.unlink(missing_ok=True)
        if failed:
            raise failed
        logger.info("Cleared all execution agent logs")


_execution_agent_logs = ExecutionAgentLogStore(_EXECUTION_LOG_DIR)


def get_execution_agent_logs() -> ExecutionAgentLogStore:
    """Get the singleton log store instance."""
    return _execution_agent_logs
