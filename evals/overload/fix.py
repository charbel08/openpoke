"""Experiment E: the short lists that OpenPoke can show instead of every name, on the people of A–C.

OpenPoke's own code writes each list from what its workers were asked and reported before the question. Everything else is
the same as in A with 1,000 workers, or as in C for the message that approves a draft.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import groupby

from evals.overload import memory, panels, poke

LIMITS = dict(zip(panels.E, ((10, 0), (10, 10)), strict=True))  # the most recently used workers, and the best matches


def _logged(person: dict, moment: str, conversation: str) -> list[tuple]:
    """What the workers had logged by then. A result is only known for a task that is still in the chat."""
    asked = [(at, name, "request", text) for name, log in person["requests"].items() for at, text in log]
    told = [(at, name, "result", text) for at, name, text in memory.reports(conversation) if name in person["requests"]]
    return sorted((entry for entry in asked + told if entry[0] < moment), key=lambda entry: entry[0])


def pages(person: dict, arms: list[str]) -> dict[tuple[str, str], dict]:
    """The arguments of poke.route for each question and list."""
    arms, found = [arm for arm in arms if arm in LIMITS], {}

    def situation(q):
        return q.get("moment", person["today"]), q.get("conversation", person["conversation"])

    asked = [q for q in panels.questions(person) if arms and not panels.exclusion(person, q, arms[0])]
    for (moment, conversation), group in groupby(sorted(asked, key=situation), key=situation):
        entries = _logged(person, moment, conversation)
        started = {name for _, name, _, _ in entries}
        with poke.workers([name for name in person["workers"] if name in started], entries):
            for q in group:
                for arm in arms:
                    body = poke.short_list(q["text"], *LIMITS[arm])
                    found[q["id"], arm] = {
                        "text": q["text"],
                        "moment": moment,
                        "conversation": conversation,
                        "names": poke.listed(body),
                        "registry": person["workers"],
                        "same_list": False,
                        "body": body,
                    }
    return found


def on_the_list(data: dict[str, dict], tasks: list[dict]) -> list[dict]:
    """How often the list has the right worker. This needs no answers, and Poke can hardly do better than this."""
    questions = {q["id"]: q for person in data.values() for q in panels.questions(person)}
    counts = defaultdict(lambda: [0, 0])
    for task in tasks:
        question, arm, attempt = task["key"].split("/")
        q = questions[question]
        if arm in LIMITS and attempt == "1" and q["right"]:
            counts[q["kind"], arm][0] += set(q["right"]) <= set(task["input"]["names"])
            counts[q["kind"], arm][1] += 1
    return [dict(kind=kind, arm=arm, listed=n, questions=of) for (kind, arm), (n, of) in sorted(counts.items())]
