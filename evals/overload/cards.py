"""The matter cards for the lists that end in "+cards".

OpenPoke's own code writes them, one after each job, from the same requests and results that the other lists show.
"""

from __future__ import annotations

from functools import cache
from inspect import getsource
from itertools import groupby
from pathlib import Path

from evals.overload import fix, jobs, models, poke
from server.openrouter_client import client
from server.services.execution import matter_cards

FILE = Path("cards") / "haiku.jsonl"


@cache
def _protocol() -> str:
    """A change in which replies survive also changes the input to the worker's next job."""
    writer = (
        matter_cards, client.request_chat_completion, poke._record, poke._write_card, poke._verify_card,
        poke._generate_card, poke.write_cards, models.from_anthropic,
    )
    return jobs.fingerprint("matter-cards-v3", *map(getsource, writer))


def _settings(model: str) -> str:
    """Render a sample through the worker log and provider adapter, without credentials or prices."""
    log = [
        ("2026-01-01T09:00", "Lamp", "request", "Buy a lamp"),
        ("2026-01-01T09:01", "Lamp", "card", "1\nMatter: Lamp\nPeople: Jo\nStatus: Asked\nAlso: light"),
        ("2026-01-02T09:00", "Lamp", "request", "Ask where it is. " * 500),
        ("2026-01-02T09:02", "Lamp", "result", "Jo & Co. sent it."),
    ]
    with poke.workers(["Lamp"], log):
        sample = matter_cards.card_request("Lamp")
    if not sample or sample[1] != 3:
        raise RuntimeError("Could not prepare the sample matter card request")
    messages = client._build_messages([{"role": "user", "content": sample[0]}], matter_cards.PROMPT)
    request = models.outgoing({"model": model, "messages": messages})
    return jobs.fingerprint(_protocol(), request, matter_cards._LONGEST, matter_cards._CARD, models.TERMINAL_STOPS)


def tasks(data: dict[str, dict], model: str) -> list[dict]:
    return _tasks(data, _settings(model))


def _tasks(data: dict[str, dict], protocol: str) -> list[dict]:
    """One per worker, because each card builds on the one before. A new request starts a new job."""
    found = []
    for who, person in data.items():
        # In poke.play a report and any request it triggers share back_at. Finish the prior
        # job first, without changing the log order used to fingerprint the archived lists.
        log = sorted(fix.saved(person), key=lambda entry: (entry[1], entry[0], entry[2] == "request"))
        for name, entries in groupby(log, key=lambda entry: entry[1]):
            if name not in person["requests"]:
                continue
            work = []
            for entry in entries:
                if entry[2] == "request" or not work:
                    work.append([])
                work[-1].append(list(entry))
            given = {"name": name, "work": work}
            found.append({"key": f"{who}/{name}", "input": given, "print": jobs.fingerprint(given, protocol)})
    return found


def _validate(needed: list[dict], rows: dict[str, dict], *, published: bool = False) -> None:
    """Each job needs a model response or the exact local card derived from its most recent draft."""
    if rows.keys() != {t["key"] for t in needed}:
        raise ValueError(
            f"{len(rows)} of {len(needed)} workers have their matter cards. "
            "Run `cards` for these people first. Completed workers will be reused. "
            "For the archived results, use `score --published-combinations` offline."
        )
    for task in needed:
        key, work = task["key"], task["input"]["work"]
        row = rows[key]
        cards, refused = row.get("cards"), row.get("refused", 0)
        ends, local, covered, draft = {}, {}, 0, ""
        for job in work:
            covered += len(job)
            ends[covered] = job[-1][0]
            for at, _, kind, text in job:
                if kind == "result" and not published:
                    draft = matter_cards.draft_card(text, at)
            if draft:
                local[covered] = draft
        if (
            "error" in row or row.get("used", {}).get("calls") != len(work) - len(local)
            or not isinstance(cards, list) or not isinstance(refused, int) or refused < 0
            or len(cards) + refused != len(work)
        ):
            raise ValueError(f"Incomplete matter card history for {key}")
        # A rejected card leaves a gap. The next accepted one must cover everything through its own job.
        last = 0
        for at, text in cards:
            count, _, card = text.partition("\n")
            through = int(count) if count.isdecimal() else 0
            if through <= last or through not in ends or ends[through] != at:
                raise ValueError(f"Invalid matter card timeline for {key}")
            if through in local and card != local.pop(through):
                raise ValueError(f"Invalid draft card for {key}")
            choice = {"finish_reason": "stop", "message": {"content": card}}
            try:
                parsed = matter_cards._read_card({"choices": [choice]})
            except ValueError as exc:
                raise ValueError(f"Invalid saved matter card for {key}: {exc}") from exc
            if parsed != card:
                raise ValueError(f"Invalid saved matter card for {key}")
            last = through
        if local:
            raise ValueError(f"Missing draft card for {key}")


def saved(path: Path, data: dict[str, dict], model: str) -> dict[str, list[tuple]]:
    """Each person's cards, oldest first, in the form of a log entry."""
    needed = tasks(data, model)
    rows = jobs.answers(path, needed)
    _validate(needed, rows)
    return _entries(data, needed, rows)


def _entries(data, needed, rows):
    found = {who: [] for who in data}
    for task in needed:
        cards = rows[task["key"]]["cards"]
        found[task["key"].partition("/")[0]] += [(at, task["input"]["name"], "card", text) for at, text in cards]
    return {who: sorted(cards, key=lambda entry: entry[0]) for who, cards in found.items()}


def write(data: dict[str, dict], paid, home: Path, model: str) -> None:
    needed = tasks(data, model)
    rows = paid(home / FILE, needed, poke.write_cards, model)
    _validate(needed, rows)
    count = sum(len(row["cards"]) for row in rows.values())
    kept = sum(row.get("refused", 0) for row in rows.values())
    print(f"{count:,} cards for {len(rows):,} workers. {kept} responses left the previous card or preview in place.")
