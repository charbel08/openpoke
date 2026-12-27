"""Runs many paid jobs at once, saves each answer as it arrives, and continues where it stopped."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import multiprocessing
import re
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from typing import Callable, Optional

from evals.overload import models

SERVER = Path(__file__).parents[2] / "server"
HISTORY_VERSION = 2  # follow report turns past notifications, even when the dispatch comes later

# Only this exact server tree and dry run have been checked against the published benchmark with shortlisting off.
# Shortlist trials also fingerprint the rendered cards, and an example of the check. Never exempt entire files from the compatibility check.
VERIFIED_SERVER = "dcbe2514611d803212238a5044303c4696121bf559df84e9700a451a0bbf179e"
ORIGINAL = "15f0e0d95a398e80a78aeca5093c852f7605f7472a5295c6c55e6a05e7dc327a"

FAILURES = 10  # give up after this many in a row


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


@lru_cache(maxsize=1)
def openpoke() -> str:
    """A fingerprint of OpenPoke's own code and of what the benchmark sends and records with it, so that answers from
    another version are never mixed in. A comment or a new price here changes neither, so paid answers stay valid."""
    everything = hashlib.sha256()
    for source in sorted([*SERVER.rglob("*.py"), *SERVER.rglob("*.md")]):
        name = str(source.relative_to(SERVER))
        if "venv" not in source.parts:
            everything.update(name.encode() + source.read_bytes())
    with ProcessPoolExecutor(1) as pool:  # it changes settings, so not in this process
        sent = pool.submit(_dry_run).result().encode()
    everything.update(sent)
    version = everything.hexdigest()
    return ORIGINAL if version == VERIFIED_SERVER else version


def _dry_run() -> str:
    from evals.overload import poke

    return fingerprint(HISTORY_VERSION, poke.dry_run())


def fingerprint(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def answers(path: Path, tasks: list[dict]) -> dict[str, dict]:
    """The saved answers to exactly these questions. One to an older version of a question does not count."""
    wanted = {(t["key"], t["print"]) for t in tasks}
    selected = {}
    for row in read(path):
        if "error" not in row and (row["key"], row["print"]) in wanted:
            if row["key"] in selected:
                raise ValueError(f"Duplicate completed trial {row['key']}")
            selected[row["key"]] = row
    return selected


def _start(model: str, ledger: Path, cap: float, total, rehearse: Optional[Callable]) -> None:
    from evals.overload import poke

    models.Line.ledger, models.Line.rehearse = models.Ledger(ledger, cap, total), rehearse
    poke.use(model)


def _work(work: Callable, task: dict) -> dict:
    models.Line.reset()
    row = {"key": task["key"], "print": task["print"]}
    try:
        row.update(work(**task["input"]))
    except Exception as exc:
        said = models.Line.failed or f"{type(exc).__name__}: {exc}"
        row["error"] = re.sub(r"\borg: [\w-]+", "org: (hidden)", said)  # answers are published, account IDs are not
    return {**row, "used": models.Line.used}


def run(
    path: Path,
    tasks: list[dict],
    work: Callable,
    model: str,
    ledger: Path,
    cap: float,
    at_once: int = 16,
    rehearse: Optional[Callable] = None,
) -> dict[str, dict]:
    """Do every task that has no answer yet. Tasks with the same group share a prompt, so the first goes alone and the
    rest can reuse what it stored. A run that has to stop raises SystemExit, so no later step uses half the
    answers."""
    if not math.isfinite(cap) or cap <= 0 or at_once < 1:
        raise ValueError("Use a finite, positive cap and at least one process")
    if len({t["key"] for t in tasks}) != len(tasks):
        raise ValueError("Duplicate job keys")
    if any(t.get("archive") for t in tasks):
        raise ValueError("Archived trials can only be scored offline")
    # Also protect Python callers that pass a score-only trial set directly to the runner.
    from evals.overload import poke

    if work is poke.route and any(
        "check" in t["input"] and t["input"]["check"].get("protocol") != poke.check_protocol() for t in tasks
    ):
        raise ValueError("Archived or incompatible creation check. Only current trials can be run or resumed.")
    path.parent.mkdir(parents=True, exist_ok=True)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.with_suffix(".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another run is using this ledger.")
        # Only look for missing answers under the lock. A run that looked earlier could buy what another has just saved.
        done = answers(path, tasks)
        waiting = [t for t in tasks if t["key"] not in done]
        if not waiting:
            return done
        total = multiprocessing.Value("d", models.Ledger.spent(ledger))
        failures, stop = 0, None
        with (
            ProcessPoolExecutor(at_once, initializer=_start, initargs=(model, ledger, cap, total, rehearse)) as pool,
            path.open("a", encoding="utf-8") as file,
        ):
            for _, group in groupby(waiting, key=lambda t: t.get("group")):
                left, running = list(group), {}
                alone, most = left[0].get("group") is not None, at_once * 2
                while (left and not stop) or running:
                    while left and not stop and len(running) < (1 if alone else most):
                        task = left.pop(0)
                        running[pool.submit(_work, work, task)] = task, most
                    for job in wait(running, return_when=FIRST_COMPLETED).done:
                        (task, allowed), row = running.pop(job), job.result()
                        if row.get("error", "").startswith("OverBudget"):
                            # Perhaps only because of what is set aside for the others, so try again with fewer at once
                            if row["used"]["calls"]:
                                # A chat is a multi-call job. Replaying it automatically would
                                # repurchase the beginning of the chat on every refusal.
                                stop = "cap reached during a partial job. Review the ledger before resuming"
                                continue
                            if allowed == 1:
                                stop = "the next request could pass the cap"
                            most = max(1, most // 2)
                            left.insert(0, task)
                            continue
                        file.write(json.dumps(row, ensure_ascii=False) + "\n")
                        file.flush()
                        alone = alone and "error" in row
                        failures = failures + 1 if "error" in row else 0
                        if "error" in row:
                            print(f"  {row['key']}: {row['error']}", flush=True)
                            if row["error"].startswith("ChargeExceeded"):
                                stop = "a charge exceeded its reservation. Review the ledger before resuming"
                        if failures >= FAILURES:
                            stop = f"{FAILURES} requests failed in a row"
                if stop:
                    break
        print(
            f"  {path.stem}: {len(answers(path, tasks))} of {len(tasks)} done, "
            f"${models.Ledger.spent(ledger):.2f} of ${cap:.2f} spent in all",
            flush=True,
        )
        if stop:
            raise SystemExit(f"Stopped: {stop}. Everything so far is saved. Run the same command again to continue.")
        return answers(path, tasks)
