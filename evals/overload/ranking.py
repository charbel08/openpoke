"""Free baselines that shorten the list. Each ranks workers from the request and their earlier work."""

from __future__ import annotations

import math
import re
from collections import Counter
from functools import lru_cache

METHODS = ("recency", "names", "bm25")


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


@lru_cache(maxsize=16_384)
def _counts(text: str) -> Counter[str]:
    # The same workers recur across panels. Only term counts are reusable, never roster-dependent BM25 weights.
    return Counter(_tokens(text))


def scores(method: str, query: str, requests: dict[str, list[tuple[str, str]]]) -> dict[str, float | str]:
    """The latest request, a word search in the names, or one in the names and everything each worker was told."""
    if method == "recency":
        return {name: max((ts for ts, _ in log), default="") for name, log in requests.items()}
    if method not in ("names", "bm25"):
        raise ValueError(f"Unknown baseline {method!r}")
    if not requests:
        return {}

    # One document per worker. BM25 uses k1=1.2, b=0.75, positive IDF and distinct query terms.
    counts = {}
    for name, log in requests.items():
        text = name if method == "names" else name + " " + " ".join(body for _, body in log)
        counts[name] = _counts(text)
    terms = sorted(set(_tokens(query)))
    df = Counter(term for doc in counts.values() for term in doc)
    avg = sum(doc.total() for doc in counts.values()) / len(counts) or 1
    weights = {t: math.log((len(counts) + 1) / (df[t] + 0.5)) for t in terms}
    result = {}
    for name, doc in counts.items():
        norm = 1.2 * (0.25 + 0.75 * doc.total() / avg)
        result[name] = sum(weights[t] * 2.2 * doc[t] / (doc[t] + norm) for t in terms if t in doc)
    return result


def hit_at(ranking: dict, right: tuple[str, ...], k: int) -> float:
    """Probability of at least one correct worker in the first k, averaging over ties."""
    eligible = ranking.keys() & set(right)
    if not eligible:
        return 0.0
    best = max(ranking[name] for name in eligible)
    slots = k - sum(value > best for value in ranking.values())
    if slots <= 0:
        return 0.0
    tied = {name for name, value in ranking.items() if value == best}
    slots = min(slots, len(tied))
    # A miss means every remaining slot went to a non-answer in this tie.
    return 1 - math.comb(len(tied - eligible), slots) / math.comb(len(tied), slots)
