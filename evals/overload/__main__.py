"""Measure overload in OpenPoke's first handoff.

make/cards/run require an explicit choice of --rehearse or --paid. Every other command is offline.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from collections import Counter
from functools import partial
from pathlib import Path

from evals.overload import curve, jobs, models, padding, panels, plan

HERE = Path(__file__).parent
MODEL = models.HAIKU  # the only model this tests
EXPERIMENTS = {
    "A": panels.A,
    "B": ("10", *panels.B, "1000"),
    "C": panels.C,
}


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="python -m evals.overload", description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    for name, detail in (
        ("make", "build and freeze people"),
        ("cards", "write every worker's matter cards, for the lists with +cards"),
        ("run", "run matched first handoffs"),
        ("score", "rebuild the exact requested report from saved trials"),
        ("offline", "audit matched panels and retrieval baselines without calling models"),
        ("review", "export blind ten-worker prompts or grade independent review files"),
    ):
        one = commands.add_parser(name, help=detail)
        one.add_argument(
            "--people", nargs="+", default=["test"], help="test, reserve, development, all, or IDs from people.json"
        )
        if name in ("make", "cards", "run"):
            mode = one.add_mutually_exclusive_group(required=True)
            mode.add_argument("--rehearse", action="store_true", help="free stand-in, isolated files")
            mode.add_argument("--paid", action="store_true", help="use providers and incur charges")
            one.add_argument("--cap", type=float, required=True, help="cumulative ledger budget in dollars")
            one.add_argument("--at-once", type=int, default=16)
        else:
            one.add_argument("--rehearse", action="store_true", help="read rehearsal files")
        if name not in ("make", "cards"):
            one.add_argument("--out", type=Path, help="directory for derived tables or review prompts")
        if name in ("run", "score"):
            if name == "score":
                archive = one.add_mutually_exclusive_group()
                archive.add_argument(
                    "--historical-check", action="store_true",
                    help="score the original two-person creation-check pilot before parallel dispatch was fixed",
                )
                archive.add_argument(
                    "--published-check", action="store_true",
                    help="score the complete archived creation-check results from commit 4558255 for A+C or D",
                )
                archive.add_argument(
                    "--published-combinations", action="store_true",
                    help="rebuild all 15 configurations at 615dabb with the original draft cards",
                )
            design = one.add_mutually_exclusive_group()
            design.add_argument("--arms", nargs="+", choices=panels.ARMS)
            design.add_argument(
                "--experiment",
                nargs="+",
                choices=(*EXPERIMENTS, "D"),
                help="A–C by default. Run D separately on its own chronological cohort",
            )
            one.add_argument(
                "--list",
                nargs="+",
                choices=(*panels.LISTS, "all"),
                default=[],
                help="also try these instead of every name, in A, in D (without +cards), and in C after a draft",
            )
        if name in ("make", "offline", "review"):
            one.add_argument("--experiment", nargs=1, choices=("D",), help="use D's separate chronological cohort")
        if name in ("run", "score", "offline"):
            one.add_argument("--tries", type=int, default=panels.TRIES)
        if name != "cards":
            one.add_argument(
                "--chat", choices=("short", "long"), help="for D: ask about the saved A–C chats, or replay 1,250 tasks"
            )
        if name == "review":
            one.add_argument("--size", type=int, choices=panels.SIZES, default=10, help="D native roster size")
            one.add_argument("--answers", nargs="+", type=Path, help="one JSONL file per independent reviewer")
    return cli


def cohort(home, ids):
    data = {}
    for who in ids:
        path = home / "people" / f"{who}.json"
        if not path.is_file():
            raise ValueError(f"Missing {who}. Run make for this cohort first.")
        person = json.loads(path.read_text(encoding="utf-8"))
        questions = person["questions"]
        filler = person.get("filler")
        if (
            not isinstance(filler, dict)
            or set(filler) != set(padding.FILLERS)
            or any(not isinstance(item, dict) or not isinstance(item.get("pages"), dict) for item in filler.values())
        ):
            raise ValueError(
                f"Missing or outdated per-page padding for {who}. Restore the saved files or rebuild the cohort."
            )
        if (
            person["person"] != who
            or person.get("history_version") != jobs.HISTORY_VERSION
            or Counter(q["kind"] for q in questions) != plan.NEED
            or len({q["id"] for q in questions}) != len(questions)
            or set(person.get("requests", {})) != set(person["workers"])
            or any("similar" not in q or panels.exclusion(person, q, "10") for q in questions)
        ):
            raise ValueError(f"Incomplete or outdated cohort for {who}. Check selection counts and rebuild.")
        data[who] = person
    return data


def run(args, home, data, paid):
    chosen = [arm for one in args.experiment or () for arm in EXPERIMENTS[one]]
    arms = list(dict.fromkeys(chosen or args.arms or panels.ARMS))
    # B borrows A's 10 and 1000 as references, but that doesn't request A's short lists.
    eligible = arms
    if args.experiment:
        eligible = [arm for one in args.experiment if one in ("A", "C") for arm in EXPERIMENTS[one]]
    short = [label for label, (arm, name) in panels.SHORT.items() if arm in eligible and name in args.list]
    if args.list and not short:
        raise ValueError("Short lists only work in A, in C after a draft, and in D")
    arms += short
    historical = getattr(args, "historical_check", False)
    published = getattr(args, "published_check", False)
    archive = getattr(args, "published_combinations", False)
    written = None
    if archive:
        from evals.overload import published_combinations

        written, tasks, rows = published_combinations.replay(home, data, arms)
    else:
        if any(panels.LISTS[name].cards for name in args.list):
            from evals.overload import cards

            written = cards.saved(home / cards.FILE, data, MODEL)
        tasks = curve.tasks(
            data, arms, args.tries, MODEL, historical_check=historical, published_check=published, cards=written
        )
    source = "Rehearsal with planted errors" if args.rehearse else f"First handoffs by {MODEL}"
    if historical:
        source += " (historical check pilot)"
    manifest = dict(
        source=source,
        model=MODEL,
        arms=arms,
        tries=args.tries,
        people=list(data),
        fixtures=jobs.fingerprint(data),
        code=jobs.openpoke(),
        trials={t["key"]: t["print"] for t in tasks},
    )
    if archive:
        manifest["archive"] = "615dabb"
        print("Archived combinations from 615dabb. These results predate the draft-card correction.")
    results = home / "results" / "haiku.jsonl"
    folder = args.out or home / "reports" / jobs.fingerprint(manifest)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "manifest.json"
    if path.exists() and json.loads(path.read_text()) != manifest:
        raise ValueError("This output directory describes another study. Choose a new --out.")
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    if short:
        from evals.overload import fix

        owners = {q["id"]: (q["kind"], *q["right"]) for p in data.values() for q in panels.questions(p) if q["right"]}
        fix.on_the_list(owners, tasks, folder)
    if args.command == "run":
        from evals.overload import poke

        rows = paid(results, tasks, poke.route, MODEL)
    elif published:
        rows = fix.published_answers(results, tasks, "A+C")
    elif not archive:
        rows = jobs.answers(results, tasks)
    if len(rows) != len(tasks):
        raise ValueError(
            f"Incomplete study ({len(rows)}/{len(tasks)} matching attempts). "
            "No estimate. Resume the same run or check the requested cohort, arms and tries."
        )
    curve.report(curve.table(data, rows), data, folder, source)
    if set(args.list) == set(panels.LISTS) and {panels.A[-1], panels.SAME[-1]} <= set(eligible):
        from evals.overload import combinations

        combinations.report(data, rows, folder)
    if archive:
        from evals.overload import draft_audit

        draft_audit.report(data, written, folder)


def execute(args):
    if not 1 <= getattr(args, "tries", 1) <= panels.TRIES:
        raise ValueError(f"Choose 1 to {panels.TRIES} tries")
    ids = sorted({i for name in args.people for i in plan.group(name)})
    if getattr(args, "published_combinations", False):
        if (
            args.command != "score" or args.rehearse or args.experiment or args.chat
            or ids != sorted(plan.group("test")) or args.tries != panels.TRIES
            or args.arms or args.list
        ):
            raise ValueError("Use score --published-combinations on its own for the complete 615dabb study")
        args.arms, args.list = [panels.A[-1], panels.SAME[-1]], ["all"]
    if "all" in getattr(args, "list", ()):
        args.list = list(panels.LISTS)
    if getattr(args, "published_check", False) and (
        args.command != "score" or args.rehearse or "LRU+BM25+check" not in args.list
    ):
        raise ValueError("--published-check requires score with the saved LRU+BM25+check trials")
    if getattr(args, "historical_check", False) and (
        args.command != "score" or args.rehearse or args.arms != ["1000"] or ids != ["dwayne", "ellen"]
        or set(args.list) != {"LRU+BM25", "LRU+BM25+check"} or args.tries != panels.TRIES
    ):
        raise ValueError(
            "The historical check pilot requires --people ellen dwayne --arms 1000 --list LRU+BM25 LRU+BM25+check"
        )
    home = HERE / "rehearsal" if args.rehearse else HERE
    chronological = "D" in (getattr(args, "experiment", None) or [])
    if not chronological and getattr(args, "size", 10) != 10:
        raise ValueError("Only D supports review at other list sizes")
    if chronological and (args.experiment != ["D"] or getattr(args, "tries", 3) != 3):
        raise ValueError("Run experiment D separately with all three position-balanced tries")
    if chronological != (getattr(args, "chat", None) is not None):
        raise ValueError("Choose --chat short or --chat long for D" if chronological else "Only D has a --chat")
    paid = None
    if args.command in ("make", "cards", "run"):
        from evals.overload import make, rehearse

        if not math.isfinite(args.cap) or args.cap <= 0 or args.at_once < 1:
            raise ValueError("Use a finite positive budget and at least one process")
        if args.rehearse:
            print("Rehearsal only. All dollar amounts are simulated.", flush=True)
            stamp, now = home / "stand-in", jobs.fingerprint(Path(rehearse.__file__).read_text(encoding="utf-8"))
            if stamp.exists() and stamp.read_text() != now:
                raise ValueError(f"The stand-in changed since the last rehearsal. Delete {home} and start again.")
            (home / "cache").mkdir(parents=True, exist_ok=True)
            stamp.write_text(now)
            os.environ["OVERLOAD_REHEARSAL_CACHE"] = str(home / "cache")
        else:
            used = list(models.PRICES) if args.command == "make" else [MODEL]
            if unset := {models.key_name(m) for m in used if not os.getenv(models.key_name(m))}:
                raise ValueError(f"Missing {' and '.join(sorted(unset))}")
        paid = partial(
            jobs.run,
            ledger=home / "spending.jsonl",
            cap=args.cap,
            at_once=args.at_once,
            rehearse=rehearse.answer if args.rehearse else None,
        )
        if args.command == "make" and not chronological:
            return make.build(ids, paid, home / "build", home / "people")
    if chronological:
        from evals.overload import chronicle

        return chronicle.execute(args, ids, home / "chronology", paid)
    data = cohort(home, ids)
    if args.command == "cards":
        from evals.overload import cards

        return cards.write(data, paid, home, MODEL)
    if args.command in ("offline", "review"):
        from evals.overload import audit

        folder = args.out or home / "reports" / args.command / jobs.fingerprint(data)
        if args.command == "review":
            return audit.review(data, folder, args.answers)
        return audit.offline(data, folder, args.tries, args.rehearse)
    run(args, home, data, paid)


def main(argv: list[str] | None = None) -> None:
    cli = parser()
    try:
        execute(cli.parse_args(argv))
    except (ValueError, FileNotFoundError, KeyError, ImportError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
