"""Decide every topic, date and right answer for one simulated person, before any message is written. Free."""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).parent
TOPICS = 1250  # more than the longest list, because Poke gives some topics a name it has used before
LIVE = 60  # the last topics are played out in full, which gives the conversation Poke sees
APART = 10  # minutes from one of those topics to the next, because each takes up to six
START, DAYS, AWAKE = datetime(2026, 1, 5, 8), 625, 14 * 60  # two topics a day, between 8:00 and 22:00
# People tend to have one of these, so the same one keeps coming up.
USUAL = {
    "Council",
    "Library",
    "Passport Office",
    "Primary School",
    "Surgery",
    "Energy",
    "Broadband",
    "Bank",
    "Hospital",
    "University",
    "Water",
    "Lettings",
    "Pensions",
    "Mortgages",
    "Phones",
    "Accountants",
    "Residents Group",
    "Allotments",
    "Sports Club",
    "Community Centre",
}
# You can ask Poke to find one of these without naming it.
FINDABLE = {
    "Appliance Repairs",
    "Auctions",
    "Bakery",
    "Books",
    "Building Services",
    "Catering",
    "Cleaning",
    "Couriers",
    "Decorators",
    "Design",
    "Electrical",
    "Electronics",
    "Events",
    "Fabrics",
    "Flowers",
    "Garden Centre",
    "Gardens",
    "Gifts",
    "Glazing",
    "Groceries",
    "Hair",
    "Heating",
    "Hire",
    "Installations",
    "Joinery",
    "Kitchen",
    "Locksmiths",
    "Market",
    "Pest Control",
    "Print",
    "Removals",
    "Security",
    "Tailors",
    "Toys",
    "Tutors",
    "Uniforms",
    "Upholstery",
    "Venues",
    "Waste",
    "nobody",
}

# How many of each to write, and how many of those the test needs. The spares replace any that fail a check. A person who
# is still short gets the next set, of the same size.
WRITE = {"return": 30, "new": 20, "follow-up": 12}
SETS = 3
NEED = {"return": 15, "new": 10, "follow-up": 5}

AGAIN = [
    "there has been no answer, so chase it",
    "one detail changes, such as the day, size or number",
    "call it off",
    "the same problem is back, or was never really solved",
    "ask one more question about it",
    "ask for written proof, a receipt or a copy",
    "it is more urgent than before, say why",
    "somebody called {name} is dealing with it now, so contact them instead",
]
REMINDER_AGAIN = ["move it to another time", "stop it", "make it more or less often", "add a detail to it"]
HINTS = {
    "contact": "Name the person or firm. Do not say what the topic is about in the same words as before.",
    "thing": "Say what it is about. Do not name the person or firm. If it is a new topic, ask for one to be found.",
    "detail": "Name neither the person or firm, nor the thing itself. Point to it with another detail from the first "
    "message, clearly enough that no other topic fits.",
}


@lru_cache(maxsize=1)
def people() -> dict[str, dict]:
    return {p["id"]: p for p in json.loads((HERE / "people.json").read_text(encoding="utf-8"))}


def group(name: str) -> list[str]:
    """10 people for the test, 10 unused ones to try a finished fix on, and 5 for trying things out until then."""
    ids = list(people())
    groups = {"test": ids[:10], "reserve": ids[10:20], "development": ids[20:], "all": ids}
    return groups.get(name) or [people()[name]["id"]]


@lru_cache(maxsize=1)
def _kinds() -> list[tuple[str, str, list[str]]]:
    lines = [line for line in (HERE / "topics.txt").read_text(encoding="utf-8").splitlines() if line[0] != "#"]
    rows = [[part.strip() for part in line.split("|")] for line in lines]
    return [(job, who, [t.strip() for t in things.split(",")] if things else []) for job, who, things in rows]


@lru_cache(maxsize=1)
def _names() -> dict[str, list[str]]:
    lines = (HERE / "names.txt").read_text(encoding="utf-8").splitlines()
    return {key: rest.split() for key, rest in (line.split(":") for line in lines)}


def _fill(job: str, person: dict) -> list[dict]:
    """Every way to fill in the blanks of one kind of topic."""
    options = {
        "place": person["places"],
        "person": person["people"],
        "child": person["child"],
        "pet": person["pet"],
        "work": person["work"],
        "supply": person["supplies"],
    }
    filled = [{}]
    for blank in re.findall(r"{(\w+)}", job):
        if blank != "thing":
            filled = [{**f, blank: value} for f in filled for value in options[blank]]
    return filled


class _Contacts:
    """Made-up firms and people. Some come up again for another job, as they do in real life."""

    def __init__(self, rng: random.Random):
        self.rng, self.known, self.used = rng, {}, set()

    def fresh(self, who: str) -> str:
        pool = _names()
        while True:
            if who == "friend":
                name = f"{self.rng.choice(pool['first'])} {self.rng.choice(pool['last'])}"
            else:
                a, b = self.rng.sample(pool["last"], 2)
                lead = self.rng.choices([a, f"{a} & {b}", self.rng.choice(pool["word"])], [4, 2, 4])[0]
                name = f"{lead} {who}"
            if name not in self.used:
                self.used.add(name)
                return name

    def pick(self, who: str) -> str:
        known = self.known.setdefault(who, [])
        if known and self.rng.random() < (0.9 if who in USUAL else 0.35):
            return self.rng.choice(known)
        known.append(self.fresh(who))
        return known[-1]


def _similar(a: dict, b: dict) -> int:
    """How easily one topic could be taken for the other. 2 or more counts as similar."""

    def first(t):
        return t["contact"].split()[0] if t["contact"] else None

    def same(key):
        return a[key] is not None and a[key] == b[key]

    return (
        3 * same("contact")
        + 2 * (not same("contact") and first(a) is not None and first(a) == first(b))
        + (3 if same("thing") else 1) * same("kind")
        + sum(a["about"].get(k) == v for k, v in b["about"].items() if k != "place")
    )


def similar(topic: dict, others: list[dict]) -> list[str]:
    scored = sorted(((_similar(topic, o), o["id"]) for o in others if o["id"] != topic["id"]), reverse=True)
    return [i for score, i in scored if score >= 2]


def plan(person_id: str) -> dict:
    person, rng = people()[person_id], random.Random(f"plan {person_id}")
    contacts = _Contacts(rng)
    pool, seen = [], set()
    for number, (job, who, things) in enumerate(_kinds()):
        filled = _fill(
            job, person
        )  # the same thing comes up at most three times, such as the oven at home and at dad's
        ways = [(f, thing) for thing in things or [None] for f in rng.sample(filled, min(3, len(filled)))]
        rng.shuffle(ways)
        if ways:
            pool.append((number, job, who, ways, len(things) or 1))

    def draw(eligible: set[str] | None = None) -> dict:
        """The next topic. No job is ever used twice."""
        while True:
            weights = [w if ways and (eligible is None or who in eligible) else 0 for _, _, who, ways, w in pool]
            if not any(weights):
                raise ValueError(f"{person_id}: no unused topics left for this kind of request")
            number, job, who, ways, _ = rng.choices(pool, weights)[0]
            about, thing = ways.pop()
            text = job.format(thing=thing, **about)
            if text not in seen:
                break
        seen.add(text)
        contact = contacts.pick(who) if eligible is None and who != "nobody" else None
        return {"kind": number, "job": text, "thing": thing, "about": about, "who": who, "contact": contact}

    minutes = sorted(rng.sample(range(DAYS * AWAKE), TOPICS))
    moments = [START + timedelta(days=m // AWAKE, minutes=m % AWAKE) for m in minutes]
    topics = [{"id": f"t{n:04}", "at": at.isoformat(timespec="minutes"), **draw()} for n, at in enumerate(moments, 1)]
    older, live = topics[:-LIVE], topics[-LIVE:]
    for before, topic in zip(live, live[1:]):  # the chat finishes one topic before it starts the next
        earliest = datetime.fromisoformat(before["at"]) + timedelta(minutes=APART)
        topic["at"] = max(topic["at"], earliest.isoformat(timespec="minutes"))

    # How the worker answers. Poke promises to show a draft before anyone is contacted, so only a task that contacts
    # nobody can be done straight away. Otherwise Poke apologizes for work that nobody approved.
    for topic in live:
        topic["beat"] = "done" if topic["who"] == "nobody" else rng.choice(["draft", "question"])
    while live[-1]["who"] == "nobody":  # the conversation ends with a draft that is waiting for an answer
        live[-1].update(draw())
    live[-1]["beat"] = "waiting"

    jobs_of = Counter(t["contact"] for t in topics)
    nameable = {who for _, _, who, _, _ in pool} - USUAL - {"nobody"}
    recent = [t for t in live[:-1] if t["who"] != "nobody"]
    returned = set()

    def questions(number: int) -> list[dict]:
        found = []
        hints = [h for h in HINTS for _ in range(WRITE["return"] // len(HINTS))]
        rng.shuffle(hints)
        step = len(older) / WRITE["return"]
        for n, hint in enumerate(hints):  # spread evenly from the oldest topic to the newest
            while (topic := older[int((n + rng.random()) * step)])["id"] in returned:
                pass
            returned.add(topic["id"])
            ways = REMINDER_AGAIN if topic["who"] == "nobody" else AGAIN
            if topic["contact"] is None or (hint == "contact" and jobs_of[topic["contact"]] > 1):
                hint = "thing"  # there is no name to give, or the name alone would fit several topics
            now = rng.choice(ways).format(name=rng.choice(_names()["first"]))
            found.append({"kind": "return", "topic": topic["id"], "hint": hint, "now": now})
        rng.shuffle(found)
        for n in range(WRITE["new"]):
            # Half name a firm or person who never came up before. The other half name nobody.
            named = n % 2 == 0
            topic = draw(nameable if named else FINDABLE)
            topic["contact"] = contacts.fresh(topic["who"]) if named else None
            found.append({"kind": "new", "topic": None, "about": topic, "hint": "contact" if named else "thing"})
        # The first set can answer the draft at the very end of the chat. Each set takes the latest topics still unused.
        changes = ["agree to it", "ask for one change to it"] if number == 1 else []
        for now in changes:
            found.append({"kind": "follow-up", "topic": live[-1]["id"], "hint": "short", "now": now})
        needed = WRITE["follow-up"] - len(changes)
        for topic in rng.sample(recent[-(needed + 4) :], needed):
            recent.remove(topic)
            # A completed job cannot be cancelled or chased for a missing answer.
            ways = AGAIN[4:6] if topic["beat"] == "done" else AGAIN[:-1]
            found.append({"kind": "follow-up", "topic": topic["id"], "hint": "thing", "now": rng.choice(ways)})
        return [{**ask, "set": number} for ask in found]

    asks = [ask for number in range(1, SETS + 1) for ask in questions(number)]
    by_id = {t["id"]: t for t in topics}
    for n, ask in enumerate(asks, 1):
        ask["id"] = f"{person_id}-{n:03}"
        topic = by_id[ask["topic"]] if ask["topic"] else {**ask["about"], "id": None}
        ask["similar"] = similar(topic, topics)
    return {"person": person_id, "topics": topics, "asks": asks}
