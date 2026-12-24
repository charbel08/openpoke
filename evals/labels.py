"""Routing policy exceptions and short follow-ups from the recorded chat.

By default a return should reuse an owner and a new topic should create a worker.
DIRECT permits answering or clarifying from history. REUSE also permits a relevant
existing worker for a new topic. Neither exception certifies the resulting work.
"""

import json
from html import escape
from pathlib import Path

_DATA = Path(__file__).parent / "data"
_policy = json.loads((_DATA / "annotations.json").read_text(encoding="utf-8"))
DIRECT: set[str] = set(_policy["direct"])
REUSE: dict[str, list[str]] = {key: row["workers"] for key, row in _policy["reuse"].items()}


def load_followups(files: dict[str, str]) -> list[dict]:
    """Cut a later transcript at the user turn, retaining the earlier snapshot's summary."""
    turns = []
    for row in json.loads((_DATA / "followups.json").read_text(encoding="utf-8")):
        anchor = files[f"conversations/{row['anchor']}.txt"]
        source = files[f"conversations/{row['source']}.txt"]
        text = escape(row["message"], quote=False)
        marker = f'\n<user_message timestamp="{row["at"]}">{text}</user_message>'
        before, match, _ = source.partition(marker)
        # A later summary might already describe this turn. Only use snapshots
        # that extend an earlier one verbatim with unsummarized events.
        if not match or not before.startswith(anchor + "\n") or "<conversation_summary>" in before[len(anchor):]:
            raise ValueError(f"Cannot reconstruct pre-turn history for {row['id']}")
        turn = {key: row[key] for key in ("id", "at", "message", "topic", "right")}
        turns.append({**turn, "conversation": before})
    return turns
