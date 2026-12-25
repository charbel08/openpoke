"""Filler that makes a short list as long as the full one, to see what a long prompt does by itself.

Names cost more tokens than plain words, so equal word counts are not equal lengths. Anthropic's free token counter says
how many words of filler are as long as the names they replace.
"""

from __future__ import annotations

import re
from html import escape
from itertools import cycle, islice

from evals.overload import models

FILLERS = {
    "neutral": ["neutral"],
    "prose": [
        "A soft breeze moved quietly across the still blue lake.",
        "The last light of day faded slowly behind the hills.",
        "The clouds drifted past and the sky grew clear again.",
        "Tiny waves rolled in and broke gently on the shore.",
        "The trees stood still as shadows fell across the valley.",
    ],
}
CLOSE = 0.01  # the filler may be this much longer or shorter than the names


def render(names) -> str:
    return "\n".join(f'<agent name="{escape(name)}" />' for name in names)


def words(text: str) -> int:
    return len(re.findall(r"\w+|[^\w\s]", text))


def pad(full: list[str], kept: list[str], filler: str, ratio: float) -> str:
    """The full list with filler in place of every name that isn't kept, so the kept ones stay where they were.

    Each line gets `ratio` words of filler for every word it had. What is lost by rounding goes to the next line.
    """
    keep, lines, owed = set(kept), [], 0.0
    if len(set(full)) != len(full) or len(keep) != len(kept) or not keep <= set(full):
        raise ValueError("Expected distinct names and a part of the full list")
    for n, name in enumerate(full):
        line = render([name])
        if name not in keep:
            owed += words(line) * ratio
            sentence = FILLERS[filler][n % len(FILLERS[filler])]
            line = " ".join(islice(cycle(sentence.split()), max(1, round(owed))))
            owed -= max(1, round(owed))
        lines.append(line)
    return "\n".join(lines)


def measure(names: list[str], filler: str, model: str) -> dict:
    """How many words of this filler are as long as one word of this list. Counts tokens, which is free."""
    goal, ratio = models.count(model, render(names)), 1.0
    for _ in range(6):
        tokens = models.count(model, pad(names, [], filler, ratio))
        if abs(tokens / goal - 1) <= CLOSE:
            return {"ratio": ratio, "tokens": tokens, "list_tokens": goal}
        ratio = round(ratio * goal / tokens, 4)
        if not 0.2 < ratio < 5:
            break  # no real text is this far off, so the counts must be wrong
    raise ValueError(f"The {filler} filler does not get close to {goal} tokens")
