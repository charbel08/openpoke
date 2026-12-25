"""Read a pinned PR #1 checkout without importing its code or extracting its chat onto disk."""

from __future__ import annotations

import hashlib
import io
import json
import random
import re
import tarfile
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from html import escape, unescape
from pathlib import Path

from .generator import Worker
from .ranking import _tokens

COMMIT = "62c98c8439515a6edbe20e0474bbaab3a910d501"
STRESS = ("stress10", "stress50", "stressall")
METHODS = ("full", "bm25", "mix")
TRIES = (1, 2, 3)

# Pin just the inputs. A source archive works as well as a git worktree.
_SHA256 = {
    "data/annotations.json": "de6d7b1872d7a7307cdbca6a8ee08364ca18428b27c549f872176081aedfcd5b",
    "data/messages.json": "efb027f42952edb3e416ec889c67568830dde7cd98006ed2c0436d87369734f6",
    "data/followups.json": "650cb1474cb529f2ca37870670e7d2d2ed8a4cde683f713dda1a2f3b9d70cc5f",
    "data/workers.json": "8eea4292527e10e94cdcf729a8f58ac4d32a635a84438f83a1fe88223946885a",
    "data/saved_chat.tar.xz": "a357e40111bf4ca716f056958e1b9be6626b650c8ec187798f4596581dfb024a",
    "results/stress.jsonl": "e40549bb7e0a1c66c4d21b222fe40ab4da7b6568fd0962dd9072c3a8a60440a5",
    "results/full.jsonl": "82634db2b62ce1d0f0311b1e40811bc83cc1183f33fc373e9f3d4736d163b277",
    "results/bm25.jsonl": "de24d27244604f6bf934838c5eed0a4beec595771cf7e6bc576d56ae0eeac86b",
    "results/mix.jsonl": "9699842de1805491a5cf326616d4846e22e7cbb2886478f86272aa10a0e2d152",
}


@dataclass
class Turn:
    id: str
    at: str
    topic: str
    query: str
    conversation: str
    right: tuple[str, ...]
    requests: dict[str, list[tuple[str, str]]]
    # Keys are (stress condition or follow-up method, attempt). These are outcomes, never ranker inputs.
    shown: dict[tuple[str, int], list[str]] = field(default_factory=dict)
    gave_to: dict[tuple[str, int], list[str]] = field(default_factory=dict)
    correct: dict[tuple[str, int], bool] = field(default_factory=dict)
    # For synthetic-name collisions only. No future names enter the turn or its ranking inputs.
    _reserved: frozenset[bytes] = field(default_factory=frozenset, repr=False)


def _read(root: Path, name: str) -> bytes:
    path = root / "evals" / name
    data = path.read_bytes() if path.is_file() else b""
    if hashlib.sha256(data).hexdigest() != _SHA256[name]:
        raise ValueError(f"Missing or changed {path}. Use the PR #1 checkout at {COMMIT}.")
    return data


def _requests(name, files):
    # Match OpenPoke's log filenames and payload escaping, including literal backslash-n.
    slug = re.sub("-+", "-", "".join(c.lower() if c.isalnum() else "-" for c in name)).strip("-") or "agent"
    log = files[f"workers/{slug}.log"]
    if not log.startswith("<agent_request "):
        raise ValueError(f"No initial request for {name}")
    return [(at, unescape(text).replace("\\n", "\n")) for at, text in
            re.findall(r'^<agent_request timestamp="([^"]+)">(.*)</agent_request>$', log, re.MULTILINE)]


def _turn(row, files, history):
    mid, at = row["id"], row["at"]
    if "source" in row:
        # The later transcript must extend a known earlier snapshot without resummarizing the target.
        anchor = files[f"conversations/{row['anchor']}.txt"]
        source = files[f"conversations/{row['source']}.txt"]
        marker = f'\n<user_message timestamp="{at}">{escape(row["message"], quote=False)}</user_message>'
        text, match, _ = source.partition(marker)
        if not match or not text.startswith(anchor + "\n") or "<conversation_summary>" in text[len(anchor):]:
            raise ValueError(f"Unverified follow-up history for {mid}")
    else:
        text = files[f"conversations/{mid}.txt"]
    if any(ts >= at for ts in re.findall(r'timestamp="([^"]+)"', text)):
        raise ValueError(f"Future event in conversation for {mid}")
    requests = {name: [(ts, body) for ts, body in log if ts < at]
                for name, log in history.items() if log[0][0] < at}
    if not set(row["right"]) <= requests.keys():
        raise ValueError(f"Owner absent at {mid}")
    return Turn(mid, at, row["topic"], row["message"], text, tuple(row["right"]), requests)


def _record(turn: Turn, label: str, row: dict):
    key = label, row["try"]
    shown, given = row["shown"], row["gave_to"]
    names = set(shown)
    size = {"stress10": 10, "stress50": 50, "bm25": 10, "mix": 10}.get(label, len(turn.requests))
    if (len(names) != len(shown) or len(names) != min(size, len(turn.requests))
            or not names <= turn.requests.keys() or len(given) != len(set(given))):
        raise ValueError(f"Invalid roster or repeated name at {turn.id} {key}")
    if label in STRESS or label == "full":
        if shown != [n for n in turn.requests if n in names] or not set(turn.right) <= names:
            raise ValueError(f"Wrong order or missing owner at {turn.id} {key}")
    if row["listed"] == "chronological":
        return  # We compare these methods only on follow-ups.
    turn.shown[key], turn.gave_to[key] = shown, given
    turn.correct[key] = bool(given) and set(given) <= set(turn.right)


def _attach(turns, rows, method):
    # Match every planned trial in the pinned files, even those omitted from our reported cohorts.
    todo = {(t.id, label, n) for t, labels in turns for label in labels for n in (TRIES if t.right else (1,))}
    lookup = {t.id: t for t, _ in turns}
    expected = "server" if method in ("stress", "full") else method
    for row in rows:
        key = row["message"], row["listed"], row["try"]
        if key not in todo or "error" in row or row["method"] != expected:
            raise ValueError(f"Unexpected, duplicate or failed {method} trial {key}")
        todo.remove(key)
        _record(lookup[key[0]], key[1] if method == "stress" else method, row)
    if todo:
        raise ValueError(f"Missing {len(todo)} {method} trials")
    if method == "stress":
        for turn in lookup.values():
            attempts = TRIES if turn.right else (1,)
            if any(not set(turn.shown["stress10", n]).issubset(turn.shown["stress50", n]) for n in attempts):
                raise ValueError(f"Stress lists are not nested at {turn.id}")


def load(root: Path) -> tuple[list[Turn], list[Turn]]:
    """Return required historical stress turns and immediate follow-ups, in source order."""
    root = Path(root)
    with tarfile.open(fileobj=io.BytesIO(_read(root, "data/saved_chat.tar.xz")), mode="r:xz") as archive:
        files = {member.name: archive.extractfile(member).read().decode() for member in archive}
    workers = json.loads(_read(root, "data/workers.json"))
    history = {w["name"]: _requests(w["name"], files) for w in workers}
    reserved = frozenset(hashlib.sha256(name.encode()).digest() for name in history)
    direct = json.loads(_read(root, "data/annotations.json"))["direct"]
    openers = [_turn(r, files, history) for r in json.loads(_read(root, "data/messages.json"))]
    followups = [_turn(r, files, history) for r in json.loads(_read(root, "data/followups.json"))]
    eligible = [t for t in openers if len(t.requests) >= 50]
    for method in ("stress", *METHODS):
        turns = ([(t, STRESS) for t in eligible] if method == "stress" else
                 [(t, ("chronological",)) for t in openers] + [(t, ("followups",)) for t in followups])
        _attach(turns, map(json.loads, _read(root, f"results/{method}.jsonl").splitlines()), method)
    for turn in eligible + followups:
        turn._reserved = reserved

    def required(turns):
        return [t for t in turns if t.right and t.id not in direct]

    return required(eligible), required(followups)


def neutral_roster(turn: Turn, attempt: int, pool: Iterable[Worker]) -> dict[str, list[tuple[str, str]]]:
    """Keep the original ten histories in place. Preserve the last request time of every replaced worker."""
    keep = set(turn.shown["stress10", attempt])
    used = set(turn.requests)
    candidates = (w for w in pool if w.name not in used and hashlib.sha256(w.name.encode()).digest() not in turn._reserved)
    roster = {}
    for name, log in turn.requests.items():
        if name in keep:
            roster[name] = list(log)
            continue
        worker = next(candidates, None)
        if worker is None:
            raise ValueError(f"Not enough distinct neutral workers for {turn.id}")
        used.add(worker.name)
        roster[worker.name] = [(max(ts for ts, _ in log), worker.request)]
    return roster


def padded_roster(turn: Turn, seed: int, size: int, pool: Iterable[Worker]) -> dict[str, list[tuple[str, str]]]:
    """Grow the recorded list to `size` workers. A smaller size is always a subset of a larger one.

    The recorded workers keep their order and history. Extra workers join at random points before the
    conversation Poke can see, which would otherwise mention them.
    """
    started = min(re.findall(r'timestamp="([^"]+)"', turn.conversation), default=turn.at)
    names = list(turn.requests)
    before = [name for name in names if turn.requests[name][0][0] < started]
    firsts, lasts = (Counter(name.split()[i] for name in names) for i in (0, -1))
    query = set(_tokens(turn.query))
    best = max(len(query.intersection(_tokens(name))) for name in turn.right)
    rng = random.Random(f"padding/{turn.id}/{seed}")
    joined, used = defaultdict(list), set(names)
    for worker in pool:
        if len(used) >= size:
            break
        # Recorded lists keep returning to the same people and job words, so extra workers do as often.
        contact, *job = worker.name.split()
        person, ending = rng.choice(names).split()[0], rng.choice(names).split()[-1]
        after = rng.choice(before)
        person = person if firsts[person] > 1 else contact
        if lasts[ending] > 1 and ending not in job:
            job.append(ending)
        name = " ".join([person, *job])
        # Leave out any that fit the message as well as the right worker does. Choosing it could be fair.
        overlap = len(query.intersection(_tokens(name)))
        if name in used or hashlib.sha256(name.encode()).digest() in turn._reserved or (overlap and overlap >= best):
            continue
        used.add(name)
        joined[after].append((name, re.sub(rf"\b{contact}\b", person, worker.request)))
    if len(used) < size:
        raise ValueError(f"Not enough extra workers for {turn.id}")
    roster = {}
    for name, log in turn.requests.items():
        roster[name] = list(log)
        roster.update((extra, [(log[0][0], request)]) for extra, request in joined[name])
    return roster


def _interval(groups):
    """Use PR #1's topic bootstrap. Each complete message contributes three paired routing decisions."""
    if len(groups) < 2:
        return None, None
    rng = random.Random(0)
    draws = []
    for _ in range(10_000):
        sample = rng.choices(groups, k=len(groups))
        draws.append(sum(x for x, _ in sample) / sum(n for _, n in sample))
    draws.sort()
    return draws[250], draws[9749]


def routing(stress: list[Turn]) -> list[dict]:
    """Correct first handoffs and paired drop from stress10, in fractions."""
    result = []
    for label in STRESS:
        topics = defaultdict(list)
        right = duplicates = 0
        for turn in sorted(stress, key=lambda t: t.id):
            for n in TRIES:
                correct = turn.correct[label, n]
                right += correct
                given = turn.gave_to[label, n]
                if given and set(given).isdisjoint(turn.requests):
                    duplicates += 1
                topics[turn.topic].append(turn.correct["stress10", n] - correct)
        groups = [(sum(g), len(g)) for g in topics.values()]
        trials = len(stress) * len(TRIES)
        low, high = _interval(groups) if label != "stress10" else (0, 0)
        result.append(dict(label=label, cases=len(stress), topics=len(topics), trials=trials, right=right,
                           duplicates=duplicates, score=right / trials,
                           drop=sum(x for x, _ in groups) / trials, low=low, high=high))
    return result


def followup_stats(followups: list[Turn]) -> list[dict]:
    """Distinguish a hidden owner from one also absent from conversation history."""
    result = []
    for label in METHODS:
        trials = [(t, (label, n)) for t in followups for n in TRIES]
        hidden = [(t, k) for t, k in trials if not set(t.right).intersection(t.shown[k])]
        right = sum(t.correct[k] for t, k in trials)
        right_hidden = sum(t.correct[k] for t, k in hidden)
        named = sum(any(escape(w, quote=False) in t.conversation for w in t.right) for t, _ in hidden)
        result.append(dict(label=label, cases=len(followups), trials=len(trials), shown=len(trials) - len(hidden),
                           right=right, right_shown=right - right_hidden, hidden=len(hidden),
                           right_hidden=right_hidden, hidden_named=named))
    return result
