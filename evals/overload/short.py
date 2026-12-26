"""The small D. Asks about tasks that the finished A–C chats now hold only in their summary.

It starts from two published files per person: people/ has the chat and the workers, and history/ has every task. Nothing
is replayed, so only the questions, their checks and the answers cost money. Two things differ from the long D.
The summary was rewritten about 4 times instead of about 94. Poke's own replies about those tasks were not kept, so the
whole exchange can't be put back.
"""

from __future__ import annotations

import json
import random
from datetime import datetime
from html import escape
from pathlib import Path

from evals.overload import chronology, jobs, make, memory, panels, plan, recall

SOURCE = Path(__file__).parent
ARMS, SIZES, QUOTA = recall.ARMS[:4], (10, 1000), {"acted": 15}
SETS = (20, 10)  # how many questions to write at first, and for anyone still short. The third set is all the rest.


def source(who: str) -> dict:
    """The finished A–C person, with every task they ever sent."""
    path = SOURCE / "history" / f"{who}.jsonl"
    if not path.is_file():
        raise ValueError(f"Missing {path.name} in history/. The small D needs a person that make finished for A–C.")
    person = json.loads((SOURCE / "people" / f"{who}.json").read_text(encoding="utf-8"))
    return {**{key: person[key] for key in ("person", "today", "workers", "conversation")}, "tasks": jobs.read(path)}


def _recent(person: dict) -> str:
    return "".join(turn["raw"] for turn in memory.turns(person["conversation"])[1])


def _entry(kind: str, at: str, text: str) -> str:
    return f'<{kind} timestamp="{datetime.fromisoformat(at)}">{escape(text, quote=False)}</{kind}>'


def chat(person: dict) -> dict:
    """The saved chat in the form of a replay. Places count tasks, because the log itself was not kept."""
    topics, tasks = plan.plan(person["person"])["topics"], {task["id"]: task for task in person["tasks"]}
    working = {name for task in tasks.values() for name in task["workers"]}
    if [task["id"] for task in person["tasks"]] != [t["id"] for t in topics] or not set(person["workers"]) <= working:
        raise ValueError(f"The tasks of {person['person']} are incomplete, or not from the same build as the chat")
    recent_from, episodes, last = memory.turns(person["conversation"])[1][0]["at"], {}, -1
    for place, topic in enumerate(topics):
        task = tasks[topic["id"]]
        episode = dict(
            gave=[{"names": task["workers"]}], start=place, end=place, reports=task.get("reports", 0), raw=""
        )
        episodes[topic["id"]] = episode
        if "reports" not in task:
            continue
        script, name = chronology.turns([topic], tasks), next(iter(task["workers"]), "")
        episode["raw"] = "\n".join(
            entry
            for t in script
            for entry in (
                _entry("user_message", t["at"], t["text"]),
                _entry("agent_message", t["back_at"], f"[SUCCESS] {name}: {t['report']}"),
            )
        )
        if script[-1]["back_at"] < recent_from:
            last = place
    return dict(
        workers=person["workers"],
        conversation=person["conversation"],
        episodes=episodes,
        summaries=[{"cutoff": last}],
    )


def summarized(person: dict, chat: dict) -> dict[str, str]:
    """The tasks that can be asked about, with their worker: carried out in the chat, now only in the summary, and by a
    worker who did nothing else and isn't named in the recent part."""
    recent, found = _recent(person), chronology.owners(chat)
    return {
        task["id"]: found[task["id"]]
        for task in person["tasks"]
        if task["id"] in found
        and task.get("reports", 0) == 1 + bool(task.get("reply", "").strip())
        and chat["episodes"][task["id"]]["end"] <= chat["summaries"][0]["cutoff"]
        and not panels.mentions(recent, found[task["id"]])
    }


def questions(who: str, topics: list[dict], usable: dict[str, str]) -> list[dict]:
    """One question about each of these tasks, in a random order."""
    rng, asks = random.Random(f"short/{who}"), []
    chosen = [topic for topic in topics if topic["id"] in usable]
    rng.shuffle(chosen)
    for n, topic in enumerate(chosen):
        hint = list(plan.HINTS)[n % len(plan.HINTS)]
        alone = topic["contact"] and sum(t["contact"] == topic["contact"] for t in topics) == 1
        asks.append(
            dict(
                id=f"{who}-s{n + 1:02}",
                kind="return",
                topic=topic["id"],
                hint="thing" if not topic["contact"] or (hint == "contact" and not alone) else hint,
                now=chronology.wish(topic, rng),
                set=1 + (n >= SETS[0]) + (n >= sum(SETS)),
                similar=plan.similar(topic, topics),
            )
        )
    return asks


def protocol(simulated: bool) -> dict:
    return {**chronology.protocol(simulated), "summaries": "as saved for A–C", "arms": list(ARMS), "sizes": list(SIZES)}


def build(ids: list[str], paid, home: Path, simulated: bool) -> None:
    builder = make.Builder(ids, paid, home / "build", home / "people", pin_writes=True)
    chats, prints = {}, {}
    for who, p in builder.plans.items():
        person = source(who)
        prints[who] = jobs.fingerprint(person)  # now, so that a change during the build is noticed too
        builder.text[who] = {task["id"]: task for task in person["tasks"] if "text" in task}
        chats[who] = chat(person)
        p["asks"] = questions(who, p["topics"], summarized(person, chats[who]))
    selected = chronology.candidates(builder, chats, QUOTA)
    chronology.prepare_memories(builder, selected, simulated, ARMS)
    builder.ready.mkdir(parents=True, exist_ok=True)
    for who, person in selected.items():
        for q in person["questions"]:
            del q["end"], q["cycles"]  # only a replay knows these
        # The chat, the workers and the edited chats are rebuilt from the A–C person, so they are not stored twice.
        views = {key: {k: v for k, v in view.items() if k != "histories"} for key, view in person["views"].items()}
        saved = dict(
            person=who,
            source=prints[who],
            protocol=protocol(simulated),
            questions=person["questions"],
            selection=person["selection"],
            views=views,
        )
        load(saved, who, simulated)
        text = json.dumps({"print": jobs.fingerprint(saved), "person": saved}, ensure_ascii=False, indent=1)
        (builder.ready / f"{who}.json").write_text(text + "\n", encoding="utf-8")
        print(f"{who}: {len(person['questions'])} questions about tasks that are only in the summary")


def load(saved: dict, who: str, simulated: bool) -> dict:
    """Check a saved person against the A–C test, and put the edited chats back together. Free."""
    if saved["person"] != who or saved["protocol"] != protocol(simulated):
        raise ValueError(f"Incompatible small D for {who}. Check the model, code and mode.")
    person, asked = source(who), saved["questions"]
    if saved.get("source") != jobs.fingerprint(person):
        raise ValueError(
            f"The A–C person behind the small D of {who} has changed. Restore it or build the small D again."
        )
    kept = {r["id"]: r for r in saved["selection"] if r["result"] == "kept"}
    if len(asked) != sum(QUOTA.values()) or {q["id"] for q in asked} != set(kept) or len(kept) != len(asked):
        raise ValueError(f"Incomplete small D for {who}")
    if len({q["topic"] for q in asked}) != len(asked):
        raise ValueError("Two questions about one task")
    whole = chat(person)
    owners = summarized(person, whole)
    for q in asked:
        (owner,), checks = q["right"], kept[q["id"]]["checks"]
        if (
            owners.get(q["topic"]) != owner
            or q["episode"] != whole["episodes"][q["topic"]]["raw"]
            or panels.mentions(q["text"], owner)
            or any(checks[j]["answer"] != "same" or checks[j]["earlier"] != q["topic"] for j in chronology.JUDGES)
            or q["assessment"] != recall.assess(person["conversation"], **chronology.member(q))
            or q["retention"] != q["assessment"]["retention"]
        ):
            raise ValueError(f"{q['id']} is not a verified question about a summarized task")
    person.update({k: saved[k] for k in ("protocol", "questions", "selection")}, arms=ARMS, sizes=SIZES, views={})
    for key, group in chronology.groups(person):
        view, members = saved["views"][key], [chronology.member(q) for q in group]
        person["views"][key] = {**view, "histories": recall.rebuild(person["conversation"], members, view)}
        recall.validate(person["conversation"], members, person["views"][key], ARMS)
    return person
