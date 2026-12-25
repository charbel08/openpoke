"""Validate an independently authored case pack. Structure alone cannot establish label quality."""

import hashlib
import json
import re
from dataclasses import fields
from functools import lru_cache
from pathlib import Path
from unicodedata import normalize

from .generator import Case, cases

_FIELDS = {field.name for field in fields(Case)}
_QUERIES = ("explicit", "implicit", "contextual", "paraphrase")


def _object(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("Duplicate JSON field in case pack")
    return row


def _text(value):
    return (isinstance(value, str) and value.strip() and value.isprintable()
            and "<" not in value and ">" not in value)


def _key(text):
    return " ".join(normalize("NFKC", text).casefold().split())


def _case(row) -> Case:
    if not isinstance(row, dict) or row.keys() != _FIELDS or row["split"] != "private":
        raise ValueError("Expected exactly the scenario fields and split='private'")
    if not isinstance(row["id"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", row["id"]):
        raise ValueError("Invalid case ID")
    if not all(_text(row[field]) for field in ("context", *_QUERIES)):
        raise ValueError("Context and queries must be nonempty, single-line, tag-free text")
    if len({_key(row[field]) for field in _QUERIES}) != len(_QUERIES):
        raise ValueError("Expected four distinct queries")

    names, request, nearby = row["names"], row["request"], row["nearby"]
    if not isinstance(names, list) or len(names) not in (0, 3):
        raise ValueError("Expected three owner names for a return or none for a new task")
    if (names and not _text(request)) or (not names and request != ""):
        raise ValueError("Expected a prior request only for returning tasks")
    if (not isinstance(nearby, list) or len(nearby) != 9
            or not all(isinstance(pair, list) and len(pair) == 2 for pair in nearby)):
        raise ValueError("Expected nine nearby [name, request] pairs")

    titles = names + [name for name, _ in nearby]
    if not all(isinstance(t, str) and re.fullmatch(r"[^\W_]+(?: [^\W_]+){2}", t) for t in titles):
        raise ValueError("Worker names must each contain three alphanumeric words")
    if len({_key(t) for t in titles}) != len(titles):
        raise ValueError("Duplicate worker name")
    requests = [body for _, body in nearby] + ([request] if names else [])
    if not all(map(_text, requests)) or len({_key(body) for body in requests}) != len(requests):
        raise ValueError("Expected distinct nonempty, single-line, tag-free worker requests")
    return Case(**{**row, "names": tuple(names), "nearby": tuple(map(tuple, nearby))})


def _tasks(case):
    if case.request:
        yield ("request", _key(case.request))
    for field in _QUERIES:
        yield ("turn", _key(case.context), _key(getattr(case, field)))


@lru_cache(maxsize=2)
def _parse(data: bytes) -> tuple[Case, ...]:
    rows = json.loads(data.decode("utf-8"), object_pairs_hook=_object)
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a nonempty JSON list of private cases")
    shipped = cases("dev") + cases("test")
    ids = {_key(case.id) for case in shipped}
    tasks = {task for case in shipped for task in _tasks(case)}
    result = []
    for number, row in enumerate(rows, 1):
        try:
            case = _case(row)
            if _key(case.id) in ids:
                raise ValueError("Duplicate or shipped case ID")
            if not tasks.isdisjoint(_tasks(case)):
                raise ValueError("Duplicate or shipped task")
        except ValueError as exc:
            raise ValueError(f"Case pack row {number}: {exc}") from exc
        ids.add(_key(case.id))
        tasks.update(_tasks(case))
        result.append(case)
    return tuple(result)


def load_pack(path: str, expected_sha256: str) -> list[Case]:
    """Re-read and verify the exact bytes on every load, including same-process resumes."""
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError("Case pack SHA256 mismatch")
    return list(_parse(data))
