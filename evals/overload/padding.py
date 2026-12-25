"""Length controls for the roster body. Removed rows never become dispatch targets."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from html import escape
from itertools import chain, cycle, islice
from pathlib import Path


def render(names) -> str:
    return "\n".join(f'<agent name="{escape(name)}" />' for name in names)


@lru_cache(maxsize=1)
def _tokenizer(path):
    from tokenizers import Tokenizer

    data = json.loads(Path(path).read_text())
    data.update(truncation=None, padding=None)
    tokenizer = Tokenizer.from_str(json.dumps(data))
    return tokenizer if hasattr(tokenizer, "encode") else tokenizer.compile()


def count(text: str, tokenizer_path=None) -> int:
    if tokenizer_path:
        return len(_tokenizer(tokenizer_path).encode(text, add_special_tokens=False).ids)
    return len(re.findall(r"\w+|[^\w\s]", text))


# Cache individual rows across sweeps without retaining whole rosters or their prefixes.
_row_count = lru_cache(maxsize=16384)(count)
_PROSE = (
    "A soft breeze moved quietly across the still blue lake.",
    "The last light of day faded slowly behind the hills.",
    "The clouds drifted past and the sky grew clear again.",
    "Tiny waves rolled in and broke gently on the shore.",
    "The trees stood still as shadows fell across the valley.",
)


@lru_cache(maxsize=512)
def _filler(units: int, ending: str, phrase: str, tokenizer_path) -> str:
    # Prefer whole words. A character-level tokenizer may need a partial last word.
    sample = " ".join(islice(cycle(phrase.split()), units + 1))
    word_ends = (match.end() for match in re.finditer(r"\S+", sample))
    for stop in chain(word_ends, range(1, len(sample))):
        line = sample[:stop] + ending
        if count(line, tokenizer_path) == units:
            return line
    raise ValueError("Could not match the removed row's length exactly")


def pad(full_names, retained_names, tokenizer_path=None, variant="neutral") -> str:
    """Keep retained rows in full-roster order and match their exact prefix lengths."""
    if variant not in ("neutral", "prose"):
        raise ValueError(f"Unknown filler variant {variant!r}")
    names, retained = list(full_names), list(retained_names)
    keep = set(retained)
    if len(set(names)) != len(names) or len(keep) != len(retained) or not keep.issubset(names):
        raise ValueError("Expected distinct names and a subset of the full roster")
    full = render(names)
    if len(keep) == len(names):
        return full

    lines = full.splitlines(keepends=True)
    result = []
    for i, (name, line) in enumerate(zip(names, lines, strict=True)):
        if name in keep:
            # The lexical counter is additive at newlines. Local tokenizers can merge
            # across rows, so verify every retained boundary on the assembled text.
            if tokenizer_path:
                expected = count("".join(lines[:i]), tokenizer_path)
                if count("".join(result), tokenizer_path) != expected:
                    raise ValueError("Could not match the prefix before a retained worker")
            result.append(line)
        else:
            phrase = "neutral" if variant == "neutral" else _PROSE[i % len(_PROSE)]
            ending = "\n" if line.endswith("\n") else ""
            result.append(_filler(_row_count(line, tokenizer_path), ending, phrase, tokenizer_path))
    body = "".join(result)
    if count(full, tokenizer_path) != count(body, tokenizer_path):
        raise ValueError("Could not match the full roster length")
    return body
