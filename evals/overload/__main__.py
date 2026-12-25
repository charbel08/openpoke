"""How often does Poke still pick the right worker as its list grows?

make   write the test with Claude (paid)
run    ask Poke (paid)
score  show the results (free)

Add --rehearse to make or run to try it for free with a stand-in for the models. The reported cost is then an estimate.
"""

from __future__ import annotations

import argparse
import os
from functools import partial
from pathlib import Path

from evals.overload import curve, jobs, make, models, plan, poke, rehearse

HERE = Path(__file__).parent
MODELS = {"haiku": models.HAIKU, "sonnet": models.SONNET}


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="python -m evals.overload", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("make", "run", "score"):
        one = commands.add_parser(name)
        one.add_argument(
            "--people", nargs="+", default=["test"], help="test, development, all, or ids from people.json"
        )
        one.add_argument("--rehearse", action="store_true", help="use the free stand-in")
        if name != "make":
            one.add_argument("--model", choices=MODELS, default="haiku")
        if name == "run":
            one.add_argument("--arms", nargs="+", choices=curve.ARMS, default=list(curve.ARMS))
            one.add_argument("--tries", type=int, default=3)
        if name != "score":
            one.add_argument(
                "--cap",
                type=float,
                required=True,
                help="the most to spend in dollars, counting everything ever recorded in spending.jsonl",
            )
            one.add_argument("--at-once", type=int, default=16)
    return cli


def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    ids = list(dict.fromkeys(i for name in args.people for i in plan.group(name)))
    home = HERE / "rehearsal" if args.rehearse else HERE
    if args.rehearse:
        (home / "cache").mkdir(parents=True, exist_ok=True)
        os.environ["OVERLOAD_REHEARSAL_CACHE"] = str(home / "cache")
    if args.command != "score":
        used = list(models.PRICES) if args.command == "make" else [MODELS[args.model]]
        if not args.rehearse and (unset := {models.key_name(m) for m in used} - os.environ.keys()):
            raise SystemExit(f"Add {' and '.join(sorted(unset))} to the .env file first.")
        paid = partial(
            jobs.run,
            ledger=home / "spending.jsonl",
            cap=args.cap,
            at_once=args.at_once,
            rehearse=rehearse.answer if args.rehearse else None,
        )
    if args.command == "make":
        make.build(ids, paid, home / "build", home / "people")
        return
    data = {who: person for who, person in curve.load(home / "people").items() if who in ids}
    if missing := [i for i in ids if i not in data]:
        raise SystemExit(f"Not made yet: {', '.join(missing)}. Run make first.")
    model = MODELS[args.model]
    results = home / "results" / f"{args.model}.jsonl"
    if args.command == "run":
        paid(results, curve.tasks(data, args.arms, args.tries, model), poke.route, model)
    curve.show(
        curve.table(
            data,
            {
                r["key"]: r
                for r in jobs.read(results)
                if "error" not in r and r["key"].split("/")[0].rsplit("-", 1)[0] in data
            },
        ),
        data,
    )


if __name__ == "__main__":
    main()
