"""Synthetic, matched routing decisions. No server state or model calls."""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape

NOW = "2027-10-14 10:00:00"
SIZES = (5, 10, 25, 50, 100, 250, 500, 1000)
_POSITIONS = (0, 25, 50, 75, 100)
_NAMING = ("descriptive", "generic", "misleading")


@dataclass(frozen=True)
class Case:
    id: str
    split: str
    context: str
    names: tuple[str, ...]
    request: str
    explicit: str
    implicit: str
    contextual: str
    paraphrase: str
    nearby: tuple[tuple[str, str], ...]

    @property
    def owner(self) -> str | None:
        return self.names[0] if self.names else None


@dataclass(frozen=True)
class Worker:
    name: str
    at: str
    request: str
    uid: int = -1  # Matched sampling only. Never shown to the model or used as a feature.


@dataclass(frozen=True)
class World:
    query: str
    conversation: str
    owner: str | None
    workers: tuple[Worker, ...]
    hard: tuple[str, ...]


def cases(split: str = "dev") -> list[Case]:
    if split not in ("dev", "test"):
        raise ValueError(f"Unknown split {split!r}")
    rows = json.loads(Path(__file__).with_name("scenarios.json").read_text(encoding="utf-8"))
    return [Case(**{**row, "names": tuple(row["names"]), "nearby": tuple(map(tuple, row["nearby"]))})
            for row in rows if row["split"] == split]


# Neutral histories pair a contact with a plausible task. All roster names, including
# owners and authored near misses, follow the same three-word title convention.
_CONTACTS = """
Adrian Aisha Alba Ali Alma Amara Andrea Anton Arturo Asha Audrey Ava Ben Beth Bianca
Blaine Bo Bonnie Brett Bruno Callum Carla Carmen Cass Charlie Chris Claire Claudia Cole
Corey Curtis Cyrus Daisy Dale Damian Dana Dani Dante Daria Daryl Dean Delia Diego Dina
Drew Dylan Eden Edith Eli Emma Eric Esther Evan Felix Fernanda Fiona Flora Frances Fred
Gabriel Gabe Gale Gavin Gia Grace Greg Greta Gus Hanna Harriet Hazel Hector Helen Henry
Hope Ian Ingrid Iris Ivan Jack Jade James Jane Jean Jenna Jesse Jin Joel Jonah Jules
Julia June Kai Kara Karen Karl Kay Kira Kris Lara Laura Lee Lena Leo Leon Liam Lila
Lillian Lisa Lois Lucia Luis Luke Mae Malik Manuel Marie Mark Maya Mel Mina Molly Morgan
Neil Nina Noah Oli Oliver Oscar Owen Pablo Paige Pat Paul Pearl Peter Priya Quinn Ralph
Ravi Ray Reid Remy Ren Rita Rosa Rose Roxanne Ruby Ryan Sage Sara Sean Sid Simone Sky
Sofia Stella Talia Ted Theo Tess Tim Tina Tobias Tony Valeria Vera Victor Violet Wayne
Wes Will Yasmin Zoe
""".split()

# Two independent actions per subject. The instruction names the same contact as the title.
_JOBS = (
    ("Piano Tuning", "Book a piano tuning with {x}."),
    ("Piano Collection", "Ask {x} when the piano can be collected."),
    ("Magazine Renewal", "Check when the magazine subscription with {x} runs out."),
    ("Magazine Artwork", "Send {x} the final artwork for the magazine cover."),
    ("Passport Appointment", "Ask {x} for the next available passport appointment."),
    ("Passport Photos", "Find the email from {x} with the passport photos."),
    ("Roof Inspection", "Arrange for {x} to inspect the roof after the storm."),
    ("Roof Invoice", "Get an itemised copy of the roofing invoice from {x}."),
    ("Football Kit", "Ask {x} for the kit list for football practice."),
    ("Football Fixtures", "Check whether {x} has sent the latest football fixtures."),
    ("Dental Checkup", "Confirm my dental checkup with {x}."),
    ("Dental Records", "Ask {x} for a copy of my dental records."),
    ("Coffee Subscription", "Change the coffee subscription with {x} to monthly deliveries."),
    ("Coffee Tasting", "Reserve a seat at the coffee tasting hosted by {x}."),
    ("Carpet Cleaning", "Get a price from {x} for cleaning the hallway carpet."),
    ("Carpet Samples", "Request wool carpet samples from {x}."),
    ("Ski Lessons", "Ask {x} about weekend ski lessons for beginners."),
    ("Ski Rental", "Check the ski rental rates with {x}."),
    ("Charity Run", "Find the entry confirmation from {x} for the charity run."),
    ("Charity Auction", "Ask {x} to donate something to the silent auction."),
    ("Tennis Coaching", "Arrange another tennis coaching session with {x}."),
    ("Tennis Membership", "Send {x} the application to join the tennis club."),
    ("Payroll Correction", "Ask {x} to correct my payroll address."),
    ("Payroll Deadline", "Check the payroll cutoff date with {x}."),
    ("Parcel Collection", "Arrange a collection for the parcel waiting at {x}'s office."),
    ("Parcel Tracking", "Get a tracking link from {x} for the missing parcel."),
    ("Birthday Invitations", "Send {x} the birthday invitation draft for review."),
    ("Birthday Cake", "Order a small birthday cake from {x}."),
    ("Broadband Outage", "Report the broadband outage to {x}."),
    ("Broadband Upgrade", "Ask {x} what it would cost to upgrade my broadband."),
    ("Car Service", "Find out when {x} can service the car."),
    ("Car Valuation", "Check the trade-in value of the car with {x}."),
    ("Portrait Session", "Book a family portrait session with {x}."),
    ("Portrait Framing", "Get a price from {x} for framing the portrait."),
    ("Meeting Minutes", "Ask {x} to circulate the minutes of the last meeting."),
    ("Meeting Agenda", "Add the budget review to the agenda for my meeting with {x}."),
    ("Lunch Reservation", "Check that {x} has reserved a table for lunch."),
    ("Lunch Expenses", "Send {x} the receipts from yesterday's working lunch."),
    ("Tent Hire", "Request a tent hire quote from {x} for the weekend."),
    ("Tent Return", "Ask {x} where to drop off the borrowed tent."),
    ("Interview Notes", "Find the interview notes {x} sent last week."),
    ("Interview Schedule", "Ask {x} to confirm the interview schedule."),
    ("Yoga Class", "Sign up for the evening yoga class with {x}."),
    ("Yoga Retreat", "Get details from {x} about the spring yoga retreat."),
    ("Hotel Cancellation", "Check the hotel cancellation policy with {x}."),
    ("Hotel Availability", "Ask {x} about vacancies at the hotel next month."),
    ("Travel Reimbursement", "Follow up with {x} about last month's travel reimbursement."),
    ("Travel Insurance", "Ask {x} if the policy covers travel outside Europe."),
)

_BACKGROUND = json.loads(Path(__file__).with_name("background.json").read_text(encoding="utf-8"))
_DETAILS = (
    "Check the details in our last exchange before getting started.",
    "I need to have this sorted before the end of next week.",
    "Use the address in my contacts and keep a copy for me.",
    "Send me a short summary of what still needs doing afterwards.",
    "Please flag any costs that we haven't discussed already.",
    "Check my work inbox as well as my personal mail.",
    "I may have another message about this in the archived folder.",
    "Look for a more recent update in the original thread first.",
)


def _ago(minutes: int) -> str:
    return str(datetime.fromisoformat(NOW) - timedelta(minutes=minutes))


def _age(case_id: str, seed: int, age: str) -> int:
    rng = random.Random(f"age/{case_id}/{seed}")
    return rng.randrange(90 * 1440, 120 * 1440) if age == "old" else rng.randrange(1, 120)


@lru_cache(maxsize=64)
def _pool(case_id: str, seed: int) -> tuple[Worker, ...]:
    rng = random.Random(f"pool/{case_id}/{seed}")
    total = SIZES[-1]
    pairs = rng.sample(range(len(_CONTACTS) * len(_JOBS)), total)
    # Independent last-request times. Leave room for a recent owner and skip
    # just the minute of the old owner to avoid timestamp ties.
    times = rng.sample(range(120, 299 * 1440), total)
    reserved = _age(case_id, seed, "old")
    # Mix in individually written titles whose subject and action occur only once.
    singletons = dict(zip(rng.sample(range(total), len(_BACKGROUND)), _BACKGROUND))
    workers = []
    for i, (pair, minutes) in enumerate(zip(pairs, times)):
        who, job = divmod(pair, len(_JOBS))
        title, text = _JOBS[job]
        contact = _CONTACTS[who]
        name, body = singletons.get(i, (f"{contact} {title}", text.format(x=contact)))
        if i not in singletons and rng.random() < 0.4:
            body += " " + rng.choice(_DETAILS)
        if minutes >= reserved:
            minutes += 1
        workers.append(Worker(name, _ago(minutes), body, i))
    return tuple(workers)


@lru_cache(maxsize=64)
def _orders(case_id: str, seed: int, returning: bool) -> dict[int, tuple[int, ...]]:
    """Grow each quartile by inserting new distractors among the previous ones."""
    rng = random.Random(f"order/{case_id}/{seed}")
    groups = [[], [], [], []]
    orders = {}
    cursor = 0
    for size in SIZES:
        count = size - int(returning)
        cuts = [round(count * p / 100) for p in _POSITIONS]
        new = list(range(cursor, count))
        rng.shuffle(new)
        for group, start, end in zip(groups, cuts, cuts[1:]):
            while len(group) < end - start:
                group.insert(rng.randrange(len(group) + 1), new.pop())
        orders[size] = tuple(i for group in groups for i in group)
        cursor = count
    return orders


def build(case: Case, size: int, seed: int, *, interference: str = "mixed", position: int = 50,
          wording: str = "implicit", naming: str = "descriptive", age: str = "old") -> World:
    """Swap near misses into fixed slots. The owner is never part of the sampled pool."""
    if size not in SIZES or position not in _POSITIONS:
        raise ValueError("Unsupported roster size or position")
    if wording not in ("explicit", "implicit", "contextual", "paraphrase") or naming not in _NAMING:
        raise ValueError("Unsupported wording or naming")
    if age not in ("old", "recent") or interference not in ("low", "mixed", "high"):
        raise ValueError("Unsupported age or interference")

    pool = _pool(case.id, seed)
    order = _orders(case.id, seed, case.owner is not None)[size]
    count = {"low": 0, "mixed": 2, "high": min(9, size - 1)}[interference]
    near = list(case.nearby)
    random.Random(f"near/{case.id}/{seed}").shuffle(near)
    hard = tuple(name for name, _ in near[:count])
    # A new topic has an extra neutral worker at size five. Preserve that worker
    # even as the high-interference roster expands from four to nine near misses.
    slots = range(9) if case.owner else (0, 1, 2, 3, 5, 6, 7, 8, 9)
    replacements = {i: Worker(name, pool[i].at, body, i) for i, (name, body) in zip(slots, near[:count])}
    workers = [replacements.get(i, pool[i]) for i in order]

    owner = None
    if case.owner:
        owner = case.names[_NAMING.index(naming)]
        minutes = _age(case.id, seed, age)
        workers.insert(round((size - 1) * position / 100), Worker(owner, _ago(minutes), case.request))
    history = f"<conversation_summary>{escape(case.context)}</conversation_summary>"
    return World(getattr(case, wording), history, owner, tuple(workers), hard)
