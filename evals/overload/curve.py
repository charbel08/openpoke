"""First handoffs on matched panels. Only visibility changes, never the dispatch registry."""

from __future__ import annotations

import csv
import json
import random
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from statistics import fmean

from evals.overload import chart, memory, panels
from evals.overload.jobs import fingerprint, openpoke
from evals.overload.models import TERMINAL_STOPS
from evals.overload.panels import ARMS, LISTS, SHORT

KINDS = ("return", "new", "follow-up", "draft")
OUTCOMES = ("right", "duplicate", "wrong worker", "right plus extra", "no worker", *TERMINAL_STOPS)


def load(folder: Path) -> dict[str, dict]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))}


def write_table(path: Path, rows: list[dict]):
    with path.open("w", encoding="utf-8", newline="") as stream:
        if rows:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)


def tasks(
    data: dict[str, dict], arms: list[str], tries: int, model: str, *,
    historical_check: bool = False, published_check: bool = False, cards: dict[str, list[tuple]] | None = None,
    published_combinations: bool = False,
) -> list[dict]:
    """Keep paired attempts together by ID, while randomizing presentation order within person."""
    if tries < 1 or len(set(arms)) != len(arms) or not arms or set(arms) - {*ARMS, *SHORT}:
        raise ValueError("Choose distinct known arms and at least one try")
    code, found = openpoke(), []
    match_drafts = any(arm in SHORT and SHORT[arm][0] in panels.SAME for arm in arms)
    for who, person in data.items():
        block, shorten = [], []
        for q in panels.questions(person):
            for arm in arms:
                if not panels.fits(q, arm) or panels.exclusion(person, q, arm):
                    continue
                for n in range(1, tries + 1):
                    given = panels.panel(person, q, SHORT.get(arm, (arm,))[0], n)
                    if given is None:
                        raise ValueError(f"Unexpected missing panel for {q['id']} {arm}")
                    task = {"key": f"{q['id']}/{arm}/{n}", "group": who, "input": given}
                    if match_drafts and q["kind"] == "draft":
                        given["names"] = panels.at_draft(person, q, given["names"], n)
                        task["pool_size"] = len(given["names"])
                    if arm in SHORT:
                        shorten.append((given, SHORT[arm][1]))
                    block.append(task)
        if shorten:
            from evals.overload import fix

            written = cards and cards[who]
            fix.shorten(person["workers"], fix.saved(person), shorten, cards=written, published_check=published_check)
        for task in block:
            if historical_check and "check" in task["input"]:
                # Rebuild the original pilot fingerprint, still checking the full saved input.
                del task["input"]["check"]["protocol"]
            if published_combinations:
                task["archive"] = "615dabb"
            # A current card run must never pick up the old experiment's answers, even for an unchanged page.
            arm = task["key"].split("/")[1]
            current_cards = arm in SHORT and LISTS[SHORT[arm][1]].cards and not published_combinations
            version = ("draft-status-v1",) if current_cards else ()
            task["print"] = fingerprint(task["input"], code, model, *version)
        random.Random(f"order {who}").shuffle(block)
        # Warm the shared prefix once. Randomize which of the long trials goes first.
        first = next((t for t in block if t["input"]["same_list"]), None)
        block.sort(key=lambda t: t is not first)
        found.extend(block)
    if not found or len({t["key"] for t in found}) != len(found):
        raise ValueError("No eligible trials or duplicate question IDs")
    return found


def mark(right: list[str], registry: list[str], gave_to: list[str]) -> str:
    """An existing worker is still an existing worker when omitted from the prompt. A blank name is nobody, and next to
    another name it is one handoff too many."""
    given = set(gave_to)
    if not any(name.strip() for name in given):
        return "no worker"
    if not right:
        return "wrong worker" if given.intersection(registry) else "right" if len(given) == 1 else "right plus extra"
    if given <= set(right):
        return "right"
    if given & set(right):
        return "right plus extra"
    return "wrong worker" if given.intersection(registry) else "duplicate"


def _recorded_check(listing: str | None, checks, registry: list[str]) -> bool:
    if listing not in LISTS or not LISTS[listing].similar or not isinstance(checks, list) or not checks:
        return False
    return all(
        isinstance(check, dict)
        and isinstance(check.get("name"), str)
        and isinstance(check.get("shown"), list)
        and check["shown"]
        and all(name in registry for name in check["shown"])
        for check in checks
    )


def outcome(key: str, row: dict, right: list[str], registry: list[str], listing: str | None) -> str:
    """Score completed handoffs even if the model stopped while considering another worker."""
    stop, later = row.get("stop_reason"), row.get("post_handoff_stop_reason")
    if stop is not None:
        if stop not in TERMINAL_STOPS or later is not None:
            raise ValueError(f"Invalid stopped trial: {key}")
        if not row["gave_to"]:
            return stop
        later = stop  # Older answers used stop_reason for both kinds of stop.
    if later is not None and (
        later not in TERMINAL_STOPS or not row["gave_to"] or not _recorded_check(listing, row.get("checked"), registry)
    ):
        raise ValueError(f"Invalid stopped trial: {key}")
    return mark(right, registry, row["gave_to"])


def table(data: dict[str, dict], rows: dict[str, dict]) -> dict:
    """arm -> person -> (question, attempt) -> outcome. Never renumber surviving attempts."""
    asked = {q["id"]: (who, q) for who, person in data.items() for q in panels.questions(person)}
    found = defaultdict(lambda: defaultdict(dict))
    for key, row in rows.items():
        question, arm, n = key.split("/")
        who, q = asked[question]
        listing = SHORT.get(arm, (arm, None))[1]
        found[arm][who][question, int(n)] = outcome(key, row, q["right"], data[who]["workers"], listing)
    return found


def share(people: dict, outcome: str = "right") -> float:
    return fmean(o == outcome for tries in people.values() for o in tries.values())


def _estimate(groups):
    """Mean of per-question differences. Resample whole people, including all their questions."""

    def mean(sample):
        return sum(d for d, _ in sample) / sum(n for _, n in sample)

    if not groups:
        raise ValueError("No shared question and attempt")
    if len(groups) == 1:
        return mean(groups), None, None
    rng = random.Random(0)
    draws = sorted(mean(rng.choices(groups, k=len(groups))) for _ in range(10_000))
    return mean(groups), draws[250], draws[9749]


def _paired(arms, weights):
    grouped, pairs = [], 0
    for who in sorted(set.intersection(*(set(arm) for arm in arms))):
        both = set.intersection(*(set(arm[who]) for arm in arms))
        differences = defaultdict(list)
        for key in sorted(both):
            differences[key[0]].append(
                sum(w * (arm[who][key] == "right") for arm, w in zip(arms, weights, strict=True))
            )
        if differences:
            grouped.append((sum(fmean(v) for v in differences.values()), len(differences)))
            pairs += len(both)
    return grouped, pairs


def change(before, after):
    return _estimate(_paired([before, after], [-1, 1])[0])


def comparisons(kind):
    """Positive is an increase in correctness. A on old returns is the primary comparison."""
    for left, right in (("10", "1000"), ("10", "100"), ("100", "1000")):
        yield "A", f"{right} minus {left}", (left, right), (-1, 1)
    for padded in panels.B:
        yield "B", f"{padded} minus short", ("10", padded), (-1, 1)
        yield "B", f"full minus {padded}", (padded, "1000"), (-1, 1)
    if kind == "follow-up":
        for size, (both, chat, listed, neither) in panels.MIXED.items():
            yield "C", f"{size}: chat benefit when listed", (listed, both), (-1, 1)
            yield "C", f"{size}: chat benefit when not listed", (neither, chat), (-1, 1)
            yield "C", f"{size}: list benefit with the task in the chat", (chat, both), (-1, 1)
            yield "C", f"{size}: list benefit without it", (neither, listed), (-1, 1)
            yield "C", f"{size}: how far one replaces the other", (both, chat, listed, neither), (-1, 1, 1, -1)
        for few, many in zip(*panels.MIXED.values()):
            yield "C", f"{many} minus 10", (few, many), (-1, 1)
    if kind == "draft":
        yield "C", "same message, 1000 minus 10", panels.SAME, (-1, 1)
    arms = panels.SAME if kind == "draft" else panels.A
    for name in LISTS:
        ends = f"{arms[0]}, {name}", f"{arms[-1]}, {name}"
        yield "C" if kind == "draft" else "A", f"{name}: 1000 minus 10", ends, (-1, 1)
    for arm in arms:
        for left, right in combinations((arm, *(f"{arm}, {name}" for name in LISTS)), 2):
            yield "C" if kind == "draft" else "A", f"{right} minus {left}", (left, right), (-1, 1)


def _splits(found: dict, data: dict, source: str) -> list[dict]:
    """The mixed lists again, by where the right worker stood and by how long ago the chat last heard from it."""
    later = {}
    for person in data.values():
        for q in person["questions"]:
            if not panels.exclusion(person, q, panels.MIXED["10"][0]):
                later[q["id"]] = memory.newer(person, q["right"][0])
    groups = defaultdict(list)
    for arm in (a for arms in panels.MIXED.values() for a in arms if a in found):
        for trials in found[arm].values():
            for (question, n), outcome in trials.items():
                groups[arm, "position", ("start", "middle", "end")[n - 1]].append(outcome == "right")
                age = "10 or more" if later[question] >= 10 else "under 10"
                groups[arm, "newer reports in the chat", age].append(outcome == "right")
    return [
        dict(source=source, arm=arm, by=by, group=group, trials=len(hits), accuracy=fmean(hits))
        for (arm, by, group), hits in sorted(groups.items())
    ]


def _curves(rows: list[dict], source: str) -> str | None:
    """Needs at least two list lengths."""
    series = []
    for kind, label, color in (
        ("return", "Old tasks", chart.GREEN),
        ("new", "New tasks", chart.BLUE),
        ("follow-up", "Follow-ups", chart.BROWN),
    ):
        shares = {int(r["arm"]): r["accuracy"] for r in rows if r["kind"] == kind and r["arm"] in panels.A}
        if len(shares) > 1:
            series.append((label, color, shares))
    subtitle = "Correct first handoffs by visible worker count, out of 1,000 registered workers"
    return chart.curves(source, subtitle, series, "See effects.csv for the paired changes.") if series else None


def _lists(rows: list[dict], source: str) -> str | None:
    """Compare the ways to list the workers. Prints a table, and draws the old tasks."""
    counts, names = defaultdict(lambda: defaultdict(lambda: [0, 0])), ("Every name", *LISTS)
    for r in rows:
        arm, name = SHORT.get(r["arm"], (r["arm"], names[0]))
        if arm in panels.A + panels.SAME:
            for kind in (r["kind"], *(("average",) if arm in panels.A else ())):  # over all questions but the drafts
                count = counts[kind, name][int(arm.split(",")[0])]
                count[0] += r["right"]
                count[1] += r["trials"]
    shares = {
        (kind, name): {size: right / of for size, (right, of) in counts[kind, name].items()}
        for kind in (*KINDS, "average")
        for name in names
        if (kind, name) in counts
    }
    print_shares({k: v for k, v in shares.items() if k[0] != "draft"})
    print_shares({k: v for k, v in shares.items() if k[0] == "draft"}, all_drafts=True)
    listings = [name for name in LISTS if ("return", name) in shares]
    if not listings:
        return None  # C alone or with B has no old-task shortlist comparison.
    if len({size for (kind, _), row in shares.items() if kind == "return" for size in row}) < 2:
        return None  # one size has no curve
    series = [
        (n, chart.GREEN if n in LISTS else chart.BLUE, shares["return", n])
        for n in names
        if ("return", n) in shares
    ]
    displays = {name.removesuffix("+cards").removesuffix("+check") for name in listings}
    notes = []
    if "names" in displays:
        notes.append("With names+check, Poke sees every name first.")
    if "LRU+BM25" in displays and "BM25" not in displays:
        notes.append("The short lists show 10 to 20 of these workers.")
    else:
        if "LRU" in displays:
            notes.append("LRU shows the 10 most recently used workers.")
        if "BM25" in displays:
            notes.append("BM25 shows up to 10 matches.")
        if "LRU+BM25" in displays:
            notes.append("LRU+BM25 shows 10 to 20 distinct workers.")
    if any(LISTS[name].similar for name in listings):
        notes.append("The check shows up to 5 before Poke creates a new one.")
    return chart.curves(source, "Old tasks: correct first handoffs by number of workers", series, " ".join(notes))


def print_shares(shares: dict[tuple[str, str], dict[int, float]], *, all_drafts: bool = False) -> None:
    """(task, list) -> number of workers -> share."""
    if not shares:
        return
    sizes = sorted({size for row in shares.values() for size in row})
    labels = ["All" if all_drafts and size == panels.SIZES[-1] else f"{size:,}" for size in sizes]
    print(f"{'Task':<10} {'List':<21}" + "".join(f"{label:>8}" for label in labels))
    for (kind, name), row in shares.items():
        print(f"{kind:<10} {name:<21}" + "".join(f"{row[s]:>8.0%}" if s in row else " " * 8 for s in sizes))


def report(found: dict, data: dict, folder: Path, source: str):
    """Only report a verified, complete plan. Never combine new tasks and existing owners."""
    kinds = {q["id"]: q["kind"] for p in data.values() for q in panels.questions(p)}
    rows, effects = [], []
    for kind in KINDS:
        groups = {}
        for arm in (*ARMS, *SHORT):
            if arm not in found:
                continue
            group = {}
            for who, results in found[arm].items():
                subset = {key: value for key, value in results.items() if kinds[key[0]] == kind}
                if subset:
                    group[who] = subset
            if not group:
                continue
            groups[arm] = group
            counts = Counter(o for trials in group.values() for o in trials.values())
            rows.append(
                dict(
                    source=source,
                    kind=kind,
                    arm=arm,
                    people=len(group),
                    questions=sum(len({q for q, _ in t}) for t in group.values()),
                    trials=counts.total(),
                    accuracy=share(group),
                    **{o.replace(" ", "_"): counts[o] for o in OUTCOMES},
                )
            )
        for experiment, label, terms, weights in comparisons(kind):
            if not set(terms) <= groups.keys():
                continue
            grouped, pairs = _paired([groups[a] for a in terms], weights)
            if not pairs:
                continue
            effect, low, high = _estimate(grouped)
            effects.append(
                dict(
                    source=source,
                    kind=kind,
                    experiment=experiment,
                    contrast=label,
                    primary=kind == "return" and terms == ("10", "1000"),
                    people=len(grouped),
                    questions=sum(n for _, n in grouped),
                    pairs=pairs,
                    change=effect,
                    low=low,
                    high=high,
                )
            )
    folder.mkdir(parents=True, exist_ok=True)
    if splits := _splits(found, data, source):
        write_table(folder / "memory.csv", splits)
    if plot := _curves(rows, source):
        (folder / "curves.svg").write_text(plot, encoding="utf-8")
    print(source)
    if SHORT.keys() & found.keys():
        if plot := _lists(rows, source):
            (folder / "lists.svg").write_text(plot, encoding="utf-8")
        # Keep the frozen trial keys for cache lookup. On matched drafts the large pool is everyone to date.
        if any(SHORT[arm][0] in panels.SAME for arm in SHORT.keys() & found.keys()):
            for row in rows:
                if row["kind"] == "draft":
                    row["arm"] = row["arm"].replace("1000", "all available")
            for effect in effects:
                if effect["kind"] == "draft":
                    effect["contrast"] = effect["contrast"].replace("1000", "all available")
    else:
        print(f"{'Task':<12} {'Workers':<22} {'Correct':>8} {'Trials':>6}")
        for row in rows:
            print(f"{row['kind']:<12} {row['arm']:<22} {row['accuracy']:>8.1%} {row['trials']:>6}")
    write_table(folder / "results.csv", rows)
    write_table(folder / "effects.csv", effects)
    for effect in effects:
        if effect["primary"]:
            ci = (
                "one person, no interval"
                if effect["low"] is None
                else f"95% interval {effect['low'] * 100:+.1f} to {effect['high'] * 100:+.1f}"
            )
            print(f"Returning tasks, 1,000 minus 10 workers  {effect['change'] * 100:+.1f} points ({ci})")
    print(folder)
    return rows, effects
