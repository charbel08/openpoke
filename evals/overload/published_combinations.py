"""Read-only reconstruction of the 15 configurations at 615dabb, before drafts had their own status."""

import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from evals.overload import cards, curve, jobs, models, panels, poke
from server.services.execution import shortlist

CARD_PROTOCOL = "9e83eae7fad4a024"
CHECK_PROTOCOL = "e1b0408755de3771"
CARDS = "0a4c38bc758f0f8f0293c08b64fe4660f860b931cfa81b1933104650b39c3b1e"
ANSWERS = "1b86172cbd696133d453b8ec7a1507cf6c4c4933feb777124d873ee1bad33d8d"


def _verified(path: Path, needed: list[dict], digest: str) -> dict:
    """Ignore later runs in the same file. Pin both the selected inputs and their entire recorded answers."""
    rows = jobs.answers(path, needed)
    encoded = json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()
    if len(rows) != len(needed) or hashlib.sha256(encoded).hexdigest() != digest:
        raise ValueError(f"Expected the complete published combinations from 615dabb in {path}")
    return rows


def cards_at_publication(home: Path, data: dict) -> dict:
    if jobs.fingerprint(data) != "0bdb5e30f215918a":
        raise ValueError("Expected the ten frozen people from 615dabb")
    needed = cards._tasks(data, CARD_PROTOCOL)
    rows = _verified(home / cards.FILE, needed, CARDS)
    cards._validate(needed, rows, published=True)
    return cards._entries(data, needed, rows)


def replay(home: Path, data: dict, arms: list[str]):
    written = cards_at_publication(home, data)
    # These prompts actually contained the old summaries, including their incorrect statuses.
    # Scope the original display and check to offline reconstruction only.
    with (
        patch.object(shortlist, "draft_status", lambda *_: ""),
        patch.object(poke, "check_protocol", lambda: CHECK_PROTOCOL),
    ):
        tasks = curve.tasks(data, arms, panels.TRIES, models.HAIKU, cards=written, published_combinations=True)
    rows = _verified(home / "results" / "haiku.jsonl", tasks, ANSWERS)
    return written, tasks, rows
