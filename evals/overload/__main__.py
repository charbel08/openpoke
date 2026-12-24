"""Matched overload experiments. Only the explicit live command contacts a provider."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path

from evals.overload.chart import svg
from evals.overload.curves import contrasts, summarize
from evals.overload.experiment import CONDITIONS, METHODS, grade, plan, prepare
from evals.overload.generator import SIZES
from evals.overload.runner import read_answers, version_of

RESULTS = Path(__file__).parents[1] / "results"


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="mode", required=True)
    report = commands.add_parser("report", help="rebuild charts and CSV from saved trials")
    report.add_argument("out", type=Path)
    for mode in ("offline", "live"):
        paid = mode == "live"
        cmd = commands.add_parser(mode, help="paid interaction loop" if paid else "free candidate inclusion")
        cmd.add_argument("--out", type=Path, required=paid, default=RESULTS / "overload")
        cmd.add_argument("--sizes", type=int, nargs="+", choices=SIZES, default=list(SIZES))
        cmd.add_argument("--methods", nargs="+", choices=METHODS,
                         default=["full"] if paid else ["full", "random", "recency", "names", "bm25"])
        cmd.add_argument("--conditions", nargs="+", choices=list(CONDITIONS), default=["reference"])
        cmd.add_argument("--seeds", type=int, nargs="+", default=[0] if paid else [0, 1, 2])
        cmd.add_argument("--split", choices=("dev", "test"), default="dev")
        cmd.add_argument("--cases", nargs="+", default=[], help="subset of scenario IDs within split")
        cmd.add_argument("--top-k", type=int, default=10)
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


def configuration(args):
    runtime = {"out", "dry_run", "cap", "max_call_cost", "jobs"}
    cfg = {k: v for k, v in vars(args).items() if k not in runtime}
    cfg.setdefault("repeats", 1)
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
    for key in ("vectors", "tokenizer"):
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


def write_table(path, records):
    with path.open("w", encoding="utf-8", newline="") as stream:
        if records:
            writer = csv.DictWriter(stream, fieldnames=list(records[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(records)


def key(t):
    return t["message"], t["listed"], t["try"]


def report(folder, manifest):
    cfg = manifest["config"]
    paid = cfg["mode"] == "live"
    tasks = {key(t): t for t in plan(cfg)}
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
            row = grade(task, row)
        rows.append(row)
    metric = "correct" if paid else "hit"
    points = summarize(rows, cfg["sizes"], metric)
    write_table(folder / "curves.csv", points)
    write_table(folder / "contrasts.csv", contrasts(rows, metric))
    (folder / "curves.svg").write_text(svg(points, cfg), encoding="utf-8")
    done = sum("error" not in row for row in rows)
    print(f"{done}/{len(rows)} complete · {'routing accuracy' if paid else 'expected owner inclusion'}")
    if paid:
        print(f"All attempts including errors: ${sum(r['cost'] for r in attempts):.5f} known, "
              f"${sum(r.get('unknown_cost', 0) for r in attempts):.5f} reserved for unknown charges")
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
        if args.mode == "report":
            manifest = json.loads(manifest_path.read_text())
            if manifest["version"] != version(manifest["config"]):
                raise ValueError("Use the same benchmark checkout used to generate these trials")
            report(folder, manifest)
            return
        cfg = configuration(args)
        tasks = plan(cfg)
        print(f"{len(tasks)} planned {args.mode} trials · {cfg['split']} · {len(cfg['sizes'])} sizes")
        if args.dry_run:
            return
        if cfg["vectors"] or cfg["tokenizer"]:
            # Fail before spending money if any item lacks a vector or can't be padded.
            for task in tasks:
                prepare(task)
        saved = {**cfg, "vectors": None, "tokenizer": None}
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
                    row, _, _, _ = prepare(task)
                    row.update(version=manifest["version"], sample_hit=row["hit"], hit=row.pop("expected_hit"))
                    print(json.dumps(row), file=out)
            temporary.replace(trials)
        report(folder, manifest)
    except (ValueError, FileNotFoundError, ImportError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
