"""Offline candidate hit rates. Run with python -m evals.baselines."""

from __future__ import annotations

import argparse
import math
import random
import re
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from evals.cases import SavedChat
from evals.labels import DIRECT

LABELS = {"recency": "Latest request", "names": "BM25 names", "bm25": "BM25 names + requests",
          "mix": "3 latest, then BM25"}
METHODS = tuple(LABELS)
KS = (1, 5, 10, 20)
RECENT = 3  # places the mix keeps for the latest requests


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def scores(method: str, query: str, requests: dict[str, list[tuple[str, str]]]) -> dict[str, float | str | tuple]:
    """Rank only the supplied history, with the current user text as the entire query."""
    if method == "recency":
        return {name: max((ts for ts, _ in log), default="") for name, log in requests.items()}
    if method == "mix":
        # Search cannot place "Send it", and the latest workers miss an old topic. This keeps some of both.
        latest, matches = scores("recency", query, requests), scores("bm25", query, requests)
        first = sorted(requests, key=lambda name: (latest[name], matches[name]), reverse=True)[:RECENT]
        return {name: (1, latest[name]) if name in first else (0, matches[name]) for name in requests}
    if method not in ("names", "bm25"):
        raise ValueError(f"Unknown baseline {method!r}")
    if not requests:
        return {}

    # One document per worker. BM25 uses k1=1.2, b=0.75, positive IDF and distinct query terms.
    counts = {}
    for name, log in requests.items():
        text = name if method == "names" else name + " " + " ".join(body for _, body in log)
        counts[name] = Counter(_tokens(text))
    terms = sorted(set(_tokens(query)))
    df = Counter(term for doc in counts.values() for term in doc)
    avg = sum(doc.total() for doc in counts.values()) / len(counts) or 1
    weights = {t: math.log((len(counts) + 1) / (df[t] + 0.5)) for t in terms}
    result = {}
    for name, doc in counts.items():
        norm = 1.2 * (0.25 + 0.75 * doc.total() / avg)
        result[name] = sum(weights[t] * 2.2 * doc[t] / (doc[t] + norm) for t in terms if t in doc)
    return result


def shortlist(method: str, query: str, requests: dict, k: int, seed: int | str) -> list[str]:
    """Pick one reproducible ranking, breaking ties independently of roster order."""
    ranking = scores(method, query, requests)
    names = sorted(ranking)
    random.Random(seed).shuffle(names)
    names.sort(key=ranking.__getitem__, reverse=True)
    return names[:max(0, k)]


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


def report(chat: SavedChat, holdout: bool = False) -> str:
    lines = ["Candidate hit rate, averaged over uniform ties. These scores measure inclusion only."]
    cohorts = [("Separate synthetic snapshot", "holdout", chat.messages_for("holdout"))] if holdout else [
        ("Chronological, all returns", "chronological", chat.messages),
        ("Chronological, required handoffs", "chronological", [m for m in chat.messages if m.id not in DIRECT]),
        ("Legacy all (synthetic history)", "all", chat.messages),
        ("Chronological short follow-ups", "chronological", chat.followups),
    ]
    for title, size, messages in cohorts:
        returns = [m for m in messages if m.right]
        hits = Counter()
        for message in returns:
            requests = chat.requests_for(message, size)
            for method in METHODS:
                ranking = scores(method, message.text, requests)
                for k in KS:
                    hits[method, k] += hit_at(ranking, message.right, k)
        lines.extend(["", f"{title} ({len(returns)} returns)"])
        if returns:
            lines.append(f"{'Method':<24}" + "".join(f"{'@' + str(k):>9}" for k in KS))
            for method, label in LABELS.items():
                lines.append(f"{label:<24}" + "".join(f"{hits[method, k] / len(returns):>9.1%}" for k in KS))
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--holdout", action="store_true", help="score only the independent snapshot")
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        print(report(SavedChat(Path(folder)), args.holdout))
