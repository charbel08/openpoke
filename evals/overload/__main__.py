"""Measure overload in OpenPoke's first handoff.

make/run require an explicit choice of --rehearse or --paid. Every other command is offline.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from collections import Counter
from functools import partial
from pathlib import Path

from evals.overload import curve, jobs, models, panels, plan

HERE = Path(__file__).parent
MODELS = {"haiku": models.HAIKU, "sonnet": models.SONNET}
EXPERIMENTS = {
    "A": panels.A,
    "B": panels.B,
    "C": ("10", *panels.C, "1000"),
    "D": panels.D,
}


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(prog="python -m evals.overload", description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    validate = commands.add_parser(
        "validate", help="reproduce #1 from saved answers and expand recorded lists offline"
    )
    validate.add_argument("--pr1", type=Path, required=True, help="pinned PR #1 checkout")
    validate.add_argument("--out", type=Path, required=True)
    for name, detail in (
        ("make", "build and freeze people"),
        ("run", "run matched first handoffs"),
        ("score", "rebuild the exact requested report from saved trials"),
        ("offline", "audit matched panels and retrieval baselines without calling models"),
        ("review", "export blind ten-worker prompts or grade independent review files"),
    ):
        one = commands.add_parser(name, help=detail)
        one.add_argument(
            "--people", nargs="+", default=["test"], help="test, development, all, or IDs from people.json"
        )
        if name in ("make", "run"):
            mode = one.add_mutually_exclusive_group(required=True)
            mode.add_argument("--rehearse", action="store_true", help="free stand-in, isolated files")
            mode.add_argument("--paid", action="store_true", help="use providers and incur charges")
            one.add_argument("--cap", type=float, required=True, help="cumulative ledger budget in dollars")
            one.add_argument("--at-once", type=int, default=16)
        else:
            one.add_argument("--rehearse", action="store_true", help="read rehearsal files")
        if name != "make":
            one.add_argument("--out", type=Path, help="directory for derived tables or review prompts")
        if name in ("run", "score"):
            one.add_argument("--model", choices=MODELS, default="haiku")
            design = one.add_mutually_exclusive_group()
            design.add_argument("--arms", nargs="+", choices=curve.ARMS)
            design.add_argument("--experiment", choices=EXPERIMENTS)
        if name in ("run", "score", "offline"):
            one.add_argument("--tries", type=int, default=3)
            one.add_argument(
                "--tokenizer", type=Path, help="optional local tokenizer.json for the length controls"
            )
        if name == "review":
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
        if (
            person["person"] != who
            or Counter(q["kind"] for q in questions) != plan.NEED
            or len({q["id"] for q in questions}) != len(questions)
            or set(person.get("requests", {})) != set(person["workers"])
            or any("similar" not in q or panels.exclusion(person, q, "10") for q in questions)
        ):
            raise ValueError(f"Incomplete or outdated cohort for {who}. Check selection counts and rebuild.")
        data[who] = person
    return data


def run(args, home, data, paid):
    model = MODELS[args.model]
    arms = list(EXPERIMENTS[args.experiment] if args.experiment else args.arms or panels.ARMS)
    tasks = curve.tasks(data, arms, args.tries, model, args.tokenizer)
    source = "Rehearsal with planted errors" if args.rehearse else f"First handoffs by {model}"
    manifest = dict(
        source=source,
        model=model,
        arms=arms,
        tries=args.tries,
        people=list(data),
        fixtures=jobs.fingerprint(data),
        code=jobs.openpoke(),
        units=hashlib.sha256(args.tokenizer.read_bytes()).hexdigest() if args.tokenizer else "lexical",
        trials={t["key"]: t["print"] for t in tasks},
    )
    results = home / "results" / f"{args.model}.jsonl"
    folder = args.out or home / "reports" / jobs.fingerprint(manifest)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "manifest.json"
    if path.exists() and json.loads(path.read_text()) != manifest:
        raise ValueError("This output directory describes another study. Choose a new --out.")
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    if args.command == "run":
        from evals.overload import poke

        rows = paid(results, tasks, poke.route, model)
    else:
        rows = jobs.answers(results, tasks)
    if len(rows) != len(tasks):
        raise ValueError(
            f"Incomplete study ({len(rows)}/{len(tasks)} matching attempts). "
            "No estimate. Resume the same run or check the requested cohort, arms and tries."
        )
    curve.report(curve.table(data, rows), data, folder, source)


def execute(args):
    if args.command == "validate":
        from evals.overload import recorded

        return recorded.validate(args.pr1, args.out)
    if getattr(args, "tries", 1) < 1:
        raise ValueError("Choose at least one try")
    if getattr(args, "tokenizer", None) and not args.tokenizer.is_file():
        raise ValueError("Supply a local tokenizer.json")
    ids = sorted({i for name in args.people for i in plan.group(name)})
    home = HERE / "rehearsal" if args.rehearse else HERE
    paid = None
    if args.command in ("make", "run"):
        from evals.overload import make, rehearse

        if not math.isfinite(args.cap) or args.cap <= 0 or args.at_once < 1:
            raise ValueError("Use a finite positive budget and at least one process")
        if args.rehearse:
            print("Rehearsal only. All dollar amounts are simulated.", flush=True)
            (home / "cache").mkdir(parents=True, exist_ok=True)
            os.environ["OVERLOAD_REHEARSAL_CACHE"] = str(home / "cache")
        else:
            used = list(models.PRICES) if args.command == "make" else [MODELS[args.model]]
            if unset := {models.key_name(m) for m in used if not os.getenv(models.key_name(m))}:
                raise ValueError(f"Missing {' and '.join(sorted(unset))}")
        paid = partial(
            jobs.run,
            ledger=home / "spending.jsonl",
            cap=args.cap,
            at_once=args.at_once,
            rehearse=rehearse.answer if args.rehearse else None,
        )
        if args.command == "make":
            return make.build(ids, paid, home / "build", home / "people")
    data = cohort(home, ids)
    if args.command in ("offline", "review"):
        from evals.overload import audit

        folder = args.out or home / "reports" / args.command / jobs.fingerprint(data)
        if args.command == "review":
            return audit.review(data, folder, args.answers)
        return audit.offline(data, folder, args.tries, args.tokenizer, args.rehearse)
    run(args, home, data, paid)


def main(argv: list[str] | None = None) -> None:
    cli = parser()
    try:
        execute(cli.parse_args(argv))
    except (ValueError, FileNotFoundError, KeyError, ImportError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
