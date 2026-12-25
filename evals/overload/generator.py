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
    at = NOW

    @property
    def right(self) -> tuple[str, ...]:
        return (self.owner,) if self.owner is not None else ()


def cases(split: str = "dev") -> list[Case]:
    if split not in ("dev", "test"):
        raise ValueError(f"Unknown split {split!r}")
    rows = json.loads(Path(__file__).with_name("scenarios.json").read_text(encoding="utf-8"))
    return [Case(**{**row, "names": tuple(row["names"]), "nearby": tuple(map(tuple, row["nearby"]))})
            for row in rows if row["split"] == split]


# Neutral histories pair a contact with a plausible task. All roster names, including
# owners and authored near misses, follow the same three-word title convention.
_CONTACTS = """
Adrian Aisha Alba Ali Alma Amara Andrea Anton Arturo Asha Audrey Ava Ben Beth Bianca Blaine Bo
Bonnie Brett Bruno Callum Carla Carmen Cass Charlie Chris Claire Claudia Cole Corey Curtis Cyrus
Daisy Dale Damian Dana Dani Dante Daria Daryl Dean Delia Diego Dina Drew Dylan Eden Edith Eli Emma
Eric Esther Evan Felix Fernanda Fiona Flora Frances Fred Gabriel Gabe Gale Gavin Gia Grace Greg
Greta Gus Hanna Harriet Hazel Hector Helen Henry Hope Ian Ingrid Iris Ivan Jack Jade James Jane
Jean Jenna Jesse Jin Joel Jonah Jules Julia June Kai Kara Karen Karl Kay Kira Kris Lara Laura Lee
Lena Leo Leon Liam Lila Lillian Lisa Lois Lucia Luis Luke Mae Malik Manuel Marie Mark Maya Mel
Mina Molly Morgan Neil Nina Noah Oli Oliver Oscar Owen Pablo Paige Pat Paul Pearl Peter Priya
Quinn Ralph Ravi Ray Reid Remy Ren Rita Rosa Rose Roxanne Ruby Ryan Sage Sara Sean Sid Simone Sky
Sofia Stella Talia Ted Theo Tess Tim Tina Tobias Tony Valeria Vera Victor Violet Wayne Wes Will
Yasmin Zoe Abby Ada Adil Ahmed Aiden Alan Alejandra Alex Alicia Allison Alyssa Amelia Amy Ana Andy
Angela Anita Ann Annie Anya April Ariel Arthur Austin Barbara Barry Basil Bella Bernard Beverley
Billy Bob Bradley Brenda Brian Bridget Brittany Bruce Caleb Cameron Cara Carlos Caroline Cary
Casey Celia Charles Chloe Christian Christopher Cindy Clara Colin Conor Craig Crystal Damon Daniel
Danielle Darcy David Dawn Deborah Dennis Derek Desiree Diana Dominic Donna Dorothy Douglas Edward
Elaine Eleanor Elena Elizabeth Ella Emily Erin Ethan Evelyn Farah Fatima Florence Frank Gareth
Gary George Gerald Gina Gordon Grant Gregory Hailey Harry Heather Hilary Holly Hugo Imani Isabel
Isla Ivy Isaac Izzy Jacqueline Jake Jason Jennifer Jeremy Jess Jessica Jill Jim John Jonathan
Joseph Joshua Joyce Juan Judith Justin Katie Kayla Keith Kevin Kim Kyle Lance Larry Lauren Leila
Lewis Lily Lin Lindsay Logan Lola Louisa Lucy Lydia Madeline Maggie Mandy Marco Martin Mary Mason
Matthew Max Megan Michael Michelle Mike Miranda Mitch Monica Nathan Nick Nicole Nora Norman Olivia
Pam Patrick Paula Pete Philip Phoebe Rachel Raj Rebecca Richard Rick Rob Robert Ron Ronald Ross
Ruth Sally Sandra Sarah Scott Selena Sharon Shawn Shelly Simon Stephen Steve Susan Taylor Thomas
Tom Tyler Vanessa Victoria Wendy William Zack Amanda Andrew Annette Blake Brendan Brooke Charlotte
Elsie Farid Gemma Georgia Imran Irene Jackie Jana Janine Josh Julian Kelly Louise Mara Naomi Oona
Renee Shelley Trevor Walter Yara Zain Alder Alpine Arcadia Ashford Aurora Avery Basin Beacon Birch
Bluebird Briar Bridge Brighton Brookfield Carlton Cedar Central Chase Chestnut Clearview Clifton
Coastal Cooper Cornerstone Crescent Crossroads Delta Dover Eastfield Echo Elm Evergreen Fairview
Fernwood Flint Forest Foxglove Franklin Glen Glenwood Grove Hamilton Hawthorn Heath Highland
Hillcrest Hilltop Hudson Hunter Irving Jackson Juniper Kingsley Kingston Lakeview Landmark Langley
Laurel Lexington Lincoln Linden Longview Madison Maple Meadow Meridian Millbrook Monroe Morris
Mountain Newbury Newport Newton Norfolk Northgate Oakwood Oxford Pacific Parker Parkside Parkview
Pine Pioneer Portland Prescott Primrose Prospect Quincy Raven Redwood Richmond Riverbend Rockford
Rosewood Royal Salem Seaside Somerset Southbank Springfield Stonebridge Summit Sunset Union Valley
Walnut Washington Waterford Wellington Westbrook Westfield Westwood Willow Windsor Woodland York
""".split()

_BANK = json.loads(Path(__file__).with_name("background.json").read_text(encoding="utf-8"))
_JOBS = {
    f"{subject} {action}": text
    for family in _BANK["families"]
    for subject in family["subjects"].split()
    for action, text in family["actions"].items()
}


def _related_jobs(rng, used):
    """Give other contacts several projects too, independent of which topic the user asks about."""
    groups = []
    for family in rng.sample(_BANK["families"], 6):
        subject = rng.choice(family["subjects"].split())
        titles = [f"{subject} {action}" for action in family["actions"] if f"{subject} {action}" not in used]
        contact, other = rng.sample(_CONTACTS, 2)
        group = []
        for i, title in enumerate(rng.sample(titles, min(len(titles), rng.randint(5, 7)))):
            who = other if i == 3 else contact
            group.append((f"{who} {title}", _JOBS[title].format(x=who, s=subject.lower())))
            used.add(title)
        groups.append(group)
    return groups


def _background(rng: random.Random, forbidden: tuple[str, ...]) -> list[tuple[str, str]]:
    """Use many distinct subject/action pairs and a few naturally recurring ones."""
    used = {name.split(" ", 1)[1] for name in forbidden}
    standalone = [(name, body) for name, body in _BANK["standalone"] if name not in forbidden]
    used.update(name.split(" ", 1)[1] for name, _ in standalone)
    groups = _related_jobs(rng, used)
    # Give unrelated workers some shared suffixes too. A collision is possible
    # for authored near misses and must not identify them by itself.
    count = SIZES[-1] - len(standalone) - sum(map(len, groups))
    pairs = count // 20
    titles = rng.sample([title for title in _JOBS if title not in used], count - pairs)
    jobs = standalone
    for i, title in enumerate(titles):
        for contact in rng.sample(_CONTACTS, 2 if i < pairs else 1):
            subject = title.split()[0].lower()
            jobs.append((f"{contact} {title}", _JOBS[title].format(x=contact, s=subject)))
    rng.shuffle(jobs)
    # Pool slots 0–8 may be replaced by near misses. Keep several unrelated
    # clusters outside those slots, and start one in the ten-worker roster.
    related = [job for group in groups for job in group]
    slots = [4, 5, 6, *sorted(rng.sample(range(9, 99), len(related) - 3))]
    fixed = dict(zip(slots, related))
    return [fixed[i] if i in fixed else jobs.pop() for i in range(SIZES[-1])]


def _ago(minutes: int) -> str:
    return str(datetime.fromisoformat(NOW) - timedelta(minutes=minutes))


def _age(case_id: str, seed: int, age: str) -> int:
    rng = random.Random(f"age/{case_id}/{seed}")
    return rng.randrange(90 * 1440, 120 * 1440) if age == "old" else rng.randrange(1, 120)


@lru_cache(maxsize=64)
def neutral_pool(case_id: str, seed: int, *, exclude: tuple[str, ...] = ()) -> tuple[Worker, ...]:
    """Return only background workers, independently of any prompt or gold answers."""
    rng = random.Random(f"pool/{case_id}/{seed}")
    jobs = _background(rng, exclude)
    # Last-request times do not depend on display order. Avoid collisions
    # with the recent owner or the exact minute assigned to the old owner.
    times = rng.sample(range(120, 299 * 1440), len(jobs))
    reserved = _age(case_id, seed, "old")
    return tuple(Worker(name, _ago(t + int(t >= reserved)), body, i)
                 for i, ((name, body), t) in enumerate(zip(jobs, times)))


@lru_cache(maxsize=64)
def _orders(case_id: str, seed: int, returning: bool) -> dict[int, tuple[tuple[int, ...], int]]:
    """Nest all five fixed cuts and one uniform random cut in the same draw."""
    rng = random.Random(f"order/{case_id}/{seed}")
    fraction = random.Random(f"position/{case_id}/{seed}").random()
    quarter = int(fraction * 4)
    groups = [[], [], [], [], []]
    orders = {}
    cursor = 0
    for size in SIZES:
        count = size - int(returning)
        cuts = [round(count * p / 100) for p in _POSITIONS]
        # A rounded cut near a quartile boundary can otherwise shrink a group
        # by one slot. Keep both sides at least as large as at the previous N.
        left = cuts[quarter] + len(groups[quarter])
        right = cuts[quarter + 1] - len(groups[quarter + 1])
        slot = min(right, max(left, int(fraction * size)))
        cuts.insert(quarter + 1, slot)
        new = list(range(cursor, count))
        rng.shuffle(new)
        for group, start, end in zip(groups, cuts, cuts[1:]):
            while len(group) < end - start:
                group.insert(rng.randrange(len(group) + 1), new.pop())
        orders[size] = tuple(i for group in groups for i in group), slot
        cursor = count
    return orders


def build(case: Case, size: int, seed: int, *, interference: str = "mixed", position: int | None = None,
          wording: str = "implicit", naming: str = "descriptive", age: str = "old") -> World:
    """Swap near misses into fixed slots. The owner is never part of the sampled pool."""
    if size not in SIZES or (position is not None and position not in _POSITIONS):
        raise ValueError("Unsupported roster size or position")
    if wording not in ("explicit", "implicit", "contextual", "paraphrase") or naming not in _NAMING:
        raise ValueError("Unsupported wording or naming")
    if age not in ("old", "recent") or interference not in ("low", "mixed", "medium", "high"):
        raise ValueError("Unsupported age or interference")

    exclude = case.names + tuple(name for name, _ in case.nearby)
    pool = neutral_pool(case.id, seed, exclude=exclude)
    order, slot = _orders(case.id, seed, case.owner is not None)[size]
    count = min(size - 1, {"low": 0, "mixed": 2, "medium": 5, "high": 9}[interference])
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
        if position is not None:
            slot = round((size - 1) * position / 100)
        workers.insert(slot, Worker(owner, _ago(minutes), case.request))
    history = f"<conversation_summary>{escape(case.context)}</conversation_summary>"
    return World(getattr(case, wording), history, owner, tuple(workers), hard)
