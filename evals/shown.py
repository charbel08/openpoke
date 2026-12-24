"""Free score: is the right worker among the ones Poke is shown? Makes no AI calls.

    python -m evals.shown
"""

from __future__ import annotations

import re
from collections import Counter
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import List

from evals.cases import SIZES, TRIES, SavedChat


def workers_shown(page: str) -> List[str]:
    return [unescape(name) for name in re.findall(r'<agent name="([^"]*)"', page)]


def report(chat: SavedChat) -> str:
    returning = [m for m in chat.messages if m.right]
    lines, missed = [f"{'Workers':<10}{'Right one shown':<20}Shown to Poke"], Counter()
    for size in SIZES:
        hits, lengths = 0, []
        tries = TRIES[:1] if size == "all" else TRIES  # the full list has no random workers to vary
        for message in returning:
            for attempt in tries:
                chat.set_up(message, size, attempt)
                shown = workers_shown(chat.page(message))
                lengths.append(len(shown))
                if set(message.right) & set(shown):
                    hits += 1
                else:
                    missed[message.id, size] += 1
        found = f"{hits} of {len(lengths)} ({100 * hits / len(lengths):.0f}%)"
        lines.append(f"{size:<10}{found:<20}{sum(lengths) / len(lengths):.0f} on average")

    texts = {m.id: m.text for m in returning}
    lines += [f"Not shown: {id}, {size} workers, {n}x: {texts[id]}" for (id, size), n in missed.items()]
    return "\n".join(lines)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        print(report(SavedChat(Path(folder))))
