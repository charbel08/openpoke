"""The matter cards for the lists that end in "+cards".

OpenPoke's own code writes them, one after each job, from the same requests and results that the other lists show.
"""

from __future__ import annotations

from functools import cache
from itertools import groupby
from pathlib import Path

from evals.overload import fix, jobs, poke
from server.services.execution import matter_cards

FILE = Path("cards") / "haiku.jsonl"


@cache
def _protocol() -> list[str]:
    """What OpenPoke sends to write a card, for a made-up worker. Other wording needs new cards."""
    long = "Ask where it is. " * 500  # so that a new limit on the length shows too
    log = [
        ("2026-01-01T09:00", "Lamp", "request", "Buy a lamp"),
        ("2026-01-01T09:01", "Lamp", "card", "1\nMatter: A lamp"),
        ("2026-01-02T09:00", "Lamp", "request", long),
        ("2026-01-02T09:02", "Lamp", "result", long),
    ]
    with poke.workers(["Lamp"], log):
        return [matter_cards.PROMPT, *map(str, matter_cards.card_request("Lamp"))]


def tasks(data: dict[str, dict], model: str) -> list[dict]:
    """One per worker, because each card builds on the one before. A new request starts a new job."""
    found = []
    for who, person in data.items():
        log = sorted(fix.saved(person), key=lambda entry: (entry[1], entry[0]))
        for name, entries in groupby(log, key=lambda entry: entry[1]):
            if name not in person["requests"]:
                continue
            work = []
            for entry in entries:
                if entry[2] == "request" or not work:
                    work.append([])
                work[-1].append(list(entry))
            given = {"name": name, "work": work}
            found.append({"key": f"{who}/{name}", "input": given, "print": jobs.fingerprint(given, _protocol(), model)})
    return found


def saved(path: Path, data: dict[str, dict], model: str) -> dict[str, list[tuple]]:
    """Each person's cards, oldest first, in the form of a log entry."""
    needed = tasks(data, model)
    rows = jobs.answers(path, needed)
    if len(rows) != len(needed):
        raise ValueError(
            f"{len(rows)} of {len(needed)} workers have their matter cards. Run `cards` for these people first."
        )
    found = {who: [] for who in data}
    for task in needed:
        cards = rows[task["key"]]["cards"]
        found[task["key"].partition("/")[0]] += [(at, task["input"]["name"], "card", text) for at, text in cards]
    return {who: sorted(cards, key=lambda entry: entry[0]) for who, cards in found.items()}


def write(data: dict[str, dict], paid, home: Path, model: str) -> None:
    rows = paid(home / FILE, tasks(data, model), poke.write_cards, model).values()
    count = sum(len(row["cards"]) for row in rows)
    kept = sum(row.get("refused", 0) for row in rows)
    print(f"{count:,} cards for {len(rows):,} workers. {kept} more were broken, so OpenPoke kept the old card.")
