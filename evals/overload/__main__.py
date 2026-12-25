"""Matched overload experiments. Only the explicit live command contacts a provider."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

from evals.overload import experiment, recorded
from evals.overload.chart import svg
from evals.overload.curves import contrasts, summarize
from evals.overload.experiment import CONDITIONS, METHODS
from evals.overload.generator import SIZES
from evals.overload.protocol import DESIGNS, design, effects, preset, write_table
from evals.overload.runner import read_answers, version_of

RESULTS = Path(__file__).parents[1] / "results"


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="mode", required=True)
    report = commands.add_parser("report", help="rebuild charts and CSV from saved trials")
    report.add_argument("out", type=Path)
    report.add_argument("--pack", help="same local case pack as the original run")
    report.add_argument("--pr1", help="local root of the pinned PR #1 checkout, for recorded messages")
    review = commands.add_parser("review", help="export blinded ten-worker prompts and a separate answer key")
    review.add_argument("--out", required=True, type=Path)
    source_options(review)
    review.add_argument("--seed", type=int, default=0)
    validate = commands.add_parser("validate", help="offline controls and comparison with PR #1")
    validate.add_argument("--pr1", required=True, type=Path, help="local root of the pinned PR #1 checkout")
    validate.add_argument("--out", type=Path, default=RESULTS / "overload" / "validation")
    validate.add_argument("--tokenizer", help="optional local tokenizer.json for experiment C")
    for mode in ("offline", "live"):
        paid = mode == "live"
        cmd = commands.add_parser(mode, help="paid interaction loop" if paid else "free candidate inclusion")
        cmd.add_argument("--out", type=Path, required=paid, default=RESULTS / "overload")
        cmd.add_argument("--experiment", choices=DESIGNS,
                         help="fixed protocol: A size, B interference, C length, D conversation × visibility")
        cmd.add_argument("--sizes", type=int, nargs="+", choices=(0, *SIZES),
                         help="workers on the list. With --pr1, 0 keeps each list as recorded")
        cmd.add_argument("--methods", nargs="+", choices=METHODS)
        cmd.add_argument("--conditions", nargs="+", choices=list(CONDITIONS))
        cmd.add_argument("--seeds", type=int, nargs="+", default=[0] if paid else [0, 1, 2])
        source_options(cmd).add_argument("--pr1", help="main test: recorded messages from the pinned PR #1 checkout")
        cmd.add_argument("--cases", nargs="+", default=[], help="subset of scenario or message IDs")
        cmd.add_argument("--top-k", type=int)
        cmd.add_argument("--tokenizer", help="optional local Hugging Face tokenizer.json for matching roster length")
        cmd.add_argument("--vectors", help="local JSON mapping exact queries and names to embeddings")
        cmd.add_argument("--dry-run", action="store_true", help="print the plan without running trials")
        if paid:
            cmd.add_argument("--model", required=True)
            cmd.add_argument("--cap", type=float, required=True, help="budget in dollars, including retries")
            cmd.add_argument("--max-call-cost", type=float, required=True, help="assumed provider bound per call")
            cmd.add_argument("--jobs", type=int, default=4)
            cmd.add_argument("--repeats", type=int, default=1, help="model draws per unchanged prompt")
    return cli


def source_options(cmd):
    source = cmd.add_mutually_exclusive_group()
    source.add_argument("--split", choices=("dev", "test"), default="dev")
    source.add_argument("--pack", help="local JSON cohort with disjoint private cases")
    return source


def configuration(args):
    runtime = {"out", "dry_run", "cap", "max_call_cost", "jobs"}
    cfg = {k: v for k, v in vars(args).items() if k not in runtime}
    cfg.setdefault("repeats", 1)
    if args.pr1:
        if any(cfg[k] for k in ("experiment", "conditions", "tokenizer", "vectors")):
            raise ValueError("Recorded messages only take --sizes, --methods, --cases, --seeds and --top-k")
        paid = args.mode == "live"
        cfg.update(split="recorded", conditions=[], top_k=10 if args.top_k is None else args.top_k,
                   sizes=[0, 1000] if paid else list(recorded.SIZES),
                   methods=["full", "mix"] if paid else list(recorded.METHODS[1:]))
        for key, allowed in (("sizes", recorded.SIZES), ("methods", recorded.METHODS)):
            cfg[key] = getattr(args, key) or cfg[key]
            if not set(cfg[key]) <= set(allowed):
                raise ValueError(f"With --pr1 choose --{key} from {', '.join(map(str, allowed))}")
    elif args.sizes and 0 in args.sizes:
        raise ValueError("Size 0 needs --pr1")
    elif args.experiment:
        settings = preset(args.experiment)
        if any(cfg[k] is not None for k in settings):
            raise ValueError("Experiments fix sizes, conditions, methods and top-k. Omit --experiment for custom runs.")
        cfg.update(settings)
    else:
        cfg["sizes"] = args.sizes or list(SIZES)
        cfg["conditions"] = args.conditions or ["reference"]
        cfg["methods"] = args.methods or (["full"] if args.mode == "live" else
                                          ["full", "random", "recency", "names", "bm25", "mix", "bm25-context"])
        cfg["top_k"] = 10 if args.top_k is None else args.top_k
    if "hidden" in cfg["methods"] and min(cfg["sizes"]) <= cfg["top_k"]:
        raise ValueError("Hidden panels need more workers than top-k")
    if min(cfg["repeats"], cfg["top_k"], getattr(args, "jobs", 1)) < 1:
        raise ValueError("repeats, jobs and top-k must be positive")
    if args.mode == "live" and not all(math.isfinite(v) and v > 0 for v in (args.cap, args.max_call_cost)):
        raise ValueError("Both cost bounds must be positive and finite")
    for key in ("sizes", "methods", "conditions", "seeds", "cases"):
        if len(cfg[key]) != len(set(cfg[key])):
            raise ValueError(f"Duplicate entries in --{key}")
    cfg["sizes"] = sorted(cfg["sizes"])
    if "embedding" in cfg["methods"] and not cfg["vectors"]:
        raise ValueError("embedding requires --vectors")
    if args.pack:
        cfg["split"] = "private"
    for key in ("vectors", "tokenizer", "pack"):
        if cfg[key]:
            source = Path(cfg[key])
            if not source.is_file():
                raise ValueError(f"Missing local file for --{key}")
            cfg[key + "_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    return cfg


def version(config):
    # Keep reports shareable. The manifest stores content hashes, never local asset paths.
    root = Path(__file__).parent
    code = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.iterdir())
            if p.suffix in (".py", ".json")}
    return version_of(config.get("model", "offline"), experiment=config, sources=code)


def key(t):
    return t["message"], t["listed"], t["try"]


def spent(attempts):
    return (f"All attempts including errors: ${sum(r['cost'] for r in attempts):.5f} known, "
            f"${sum(r.get('unknown_cost', 0) for r in attempts):.5f} reserved for unknown charges")


def source(cfg):
    return recorded if cfg["split"] == "recorded" else experiment


def report(folder, manifest, pack=None, pr1=None):
    cfg = {**manifest["config"], "pack": pack, "pr1": pr1}
    if (cfg["split"] == "recorded") != bool(pr1):
        raise ValueError("Pass --pr1 only for runs on recorded messages")
    if (cfg["split"] == "private") != bool(pack):
        raise ValueError("Pass --pack only for private runs and supply the same file when reporting")
    if pack and hashlib.sha256(Path(pack).read_bytes()).hexdigest() != cfg["pack_sha256"]:
        raise ValueError("Case pack changed since the original run")
    paid = cfg["mode"] == "live"
    tasks = {key(t): t for t in source(cfg).plan(cfg)}
    attempts = read_answers(folder / "trials.jsonl")
    latest = {}
    for row in attempts:
        ident = key(row)
        if row["version"] != manifest["version"] or ident not in tasks:
            raise ValueError("Results do not match the manifest")
        if ident in latest and "error" not in latest[ident]:
            raise ValueError(f"Repeated completed trial {ident}")
        latest[ident] = row

    rows = []
    for ident, task in tasks.items():
        row = latest.get(ident, {**task, "error": "not attempted"})
        if paid and "error" not in row:
            row = source(cfg).grade(task, row)
        rows.append(row)
    if pr1:
        recorded.report(folder, rows, cfg)
        if paid:
            print(spent(attempts))
        return
    if cfg["experiment"] and not paid:
        if any("error" in r for r in rows):
            raise ValueError("Incomplete offline design. Rerun the experiment.")
        write_table(folder / "design.csv", design(rows))
        print(f"{len(rows)} panels built for {cfg['experiment']}. No model decisions. See {folder / 'design.csv'}")
        return
    if cfg["experiment"]:
        write_table(folder / "effects.csv", effects(cfg["experiment"], rows))
    metric = "correct" if paid else "hit"
    points = summarize(rows, cfg["sizes"], metric)
    write_table(folder / "curves.csv", points)
    write_table(folder / "contrasts.csv", contrasts(rows, metric))
    (folder / "curves.svg").write_text(svg(points, cfg), encoding="utf-8")
    done = sum("error" not in row for row in rows)
    print(f"{done}/{len(rows)} complete · {'routing accuracy' if paid else 'expected owner inclusion'}")
    if paid:
        print(spent(attempts))
    print(f"{'Tasks':<8}{'Condition':<14}{'Method':<17}" + "".join(f"{n:>8}" for n in cfg["sizes"]) + "     C90")
    for p in points:
        if p["size"] == cfg["sizes"][0]:
            print(f"{p['kind']:<8}{p['condition']:<14}{p['method']:<17}", end="")
        print(f"{p['score']:>8.1%}" if p["score"] is not None else "       —", end="")
        if p["size"] == cfg["sizes"][-1]:
            cap = str(p["capacity"] or "—")
            print(f"{('≥' if p['capacity_censored'] else '') + cap:>8}")
    if done < len(rows):
        print("INCOMPLETE. Available cases only. No capacity estimate for incomplete series.")
    print(folder / "curves.svg")


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    folder = args.out
    manifest_path, trials = folder / "manifest.json", folder / "trials.jsonl"
    try:
        if args.mode == "review":
            from evals.overload.review import export
            total = export(folder, args.split, args.seed, args.pack)
            print(f"{total} blinded prompts in {folder}/review.jsonl. Keep key.jsonl separate.")
            return
        if args.mode == "validate":
            from evals.overload.validation import validate
            validate(args.pr1, folder, args.tokenizer)
            return
        if args.mode == "report":
            manifest = json.loads(manifest_path.read_text())
            # Recorded runs check every prompt instead, so later code changes don't make a paid run unreadable.
            if not args.pr1 and manifest["version"] != version(manifest["config"]):
                raise ValueError("Use the same benchmark checkout used to generate these trials")
            report(folder, manifest, args.pack, args.pr1)
            return
        cfg = configuration(args)
        tasks = source(cfg).plan(cfg)
        print(f"{len(tasks)} planned {args.mode} trials · {cfg['split']} · roster sizes {cfg['sizes']}")
        if args.dry_run:
            return
        if args.mode == "live" and (cfg["vectors"] or cfg["tokenizer"] or cfg["experiment"] or cfg["pr1"]):
            # Fail before spending money if any item lacks a vector or can't be padded.
            for task in tasks:
                source(cfg).prepare(task)
        saved = {**cfg, "vectors": None, "tokenizer": None, "pack": None, "pr1": None}
        manifest = {"config": saved, "version": version(saved)}
        folder.mkdir(parents=True, exist_ok=True)
        if manifest_path.exists():
            if manifest != json.loads(manifest_path.read_text()):
                raise ValueError("Different benchmark settings or code. Use a fresh --out directory.")
        elif trials.exists():
            raise ValueError("Trials already exist without a manifest. Use a fresh --out directory.")
        else:
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        if args.mode == "live":
            from evals.overload.live import execute
            print(execute(trials, tasks, manifest["version"], args.model, args.cap, args.max_call_cost, args.jobs))
        else:
            temporary = trials.with_suffix(".tmp")
            with temporary.open("w") as out:
                for task in tasks:
                    row, _, _, _ = source(cfg).prepare(task)
                    row.update(version=manifest["version"], sample_hit=row["hit"], hit=row.pop("expected_hit"))
                    print(json.dumps(row), file=out)
            temporary.replace(trials)
        report(folder, manifest, args.pack, args.pr1)
    except (ValueError, FileNotFoundError, ImportError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
