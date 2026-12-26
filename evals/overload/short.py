"""The small D. Asks about tasks that the finished A–C chats now hold only in their summary.

Nothing is replayed, so only the questions, their checks and the answers cost money. Two things differ from the long D.
The summary was rewritten about 4 times instead of about 94. Poke's own replies about those tasks were not kept, so the
whole exchange can't be put back.
"""

from __future__ import annotations

import io
import json
import random
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from html import escape
from pathlib import Path

from evals.overload import chronology, jobs, make, memory, panels, plan, recall

SOURCE = Path(__file__).parent  # the finished people of A–C, and what was saved while making them
ARMS, SIZES, QUOTA = recall.ARMS[:4], (10, 1000), {"acted": 15}
SETS = (20, 10)  # how many questions to write at first, and for anyone still short. The third set is all the rest.


def _saved(path: Path, tasks: list[dict], *_, **__) -> dict:
    """Takes the place of jobs.run, so that reading the old build can never buy anything."""
    return jobs.answers(path, tasks)


def finished(ids: list[str]) -> make.Builder:
    """Every text and chat behind the A–C people, exactly as they were saved."""
    builder = make.Builder(ids, _saved, SOURCE / "build", SOURCE / "people")
    with redirect_stdout(io.StringIO()):
        builder.write()
        if any(len(builder.text[who]) < plan.TOPICS * 0.95 for who in ids):
            raise ValueError("The small D is built from the saved A–C build, which only the computer that made it has.")
        builder.name()
    return builder


def source(who: str) -> dict:
    person = json.loads((SOURCE / "people" / f"{who}.json").read_text(encoding="utf-8"))
    return {key: person[key] for key in ("person", "today", "workers", "conversation", "requests")}


def _recent(person: dict) -> str:
    return "".join(turn["raw"] for turn in memory.turns(person["conversation"])[1])


def _entry(kind: str, at: str, text: str) -> str:
    return f'<{kind} timestamp="{datetime.fromisoformat(at)}">{escape(text, quote=False)}</{kind}>'


def chat(builder: make.Builder, who: str, person: dict) -> dict:
    """The saved chat in the form of a replay. Places count tasks, because the log itself was not kept."""
    topics, recent_from = builder.plans[who]["topics"], memory.turns(person["conversation"])[1][0]["at"]
    if builder.chats[who]["conversation"] != person["conversation"]:
        raise ValueError(f"The saved chat of {who} is not the one in the test")
    workers, _, _, blank = builder._history(who, topics)
    episodes, last = {}, -1
    for place, topic in enumerate(topics):
        names, ident = workers[topic["id"]] + [""] * (topic["id"] in blank), topic["id"]
        episode = episodes[ident] = dict(gave=[{"names": names}], start=place, end=place, reports=0, raw="")
        if "beat" not in topic or ident not in builder.text[who]:
            continue
        script = chronology.turns([topic], builder.text[who])
        said = {(g["at"], g["text"]) for g in builder.chats[who]["gave"] if any(n.strip() for n in g["names"])}
        episode["reports"] = sum((t["at"], t["text"]) in said for t in script)
        episode["raw"] = "\n".join(
            entry
            for t in script
            for entry in (
                _entry("user_message", t["at"], t["text"]),
                _entry("agent_message", t["back_at"], f"[SUCCESS] {next(iter(names), '')}: {t['report']}"),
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


def questions(who: str, topics: list[dict], chat: dict, texts: dict, recent: str) -> list[dict]:
    """One question about every task that is now only in the summary, in a random order."""
    rng, owners, usable = random.Random(f"short/{who}"), chronology.owners(chat), []
    for topic in topics:
        owner, episode = owners.get(topic["id"]), chat["episodes"][topic["id"]]
        summarized = episode["end"] <= chat["summaries"][0]["cutoff"]
        if owner and episode["raw"] and summarized and not panels.mentions(recent, owner):
            if episode["reports"] == 1 + bool(texts[topic["id"]]["reply"].strip()):
                usable.append(topic)
    rng.shuffle(usable)
    asks = []
    for n, topic in enumerate(usable):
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
    old = finished(ids)
    builder = make.Builder(ids, paid, home / "build", home / "people", pin_writes=True)
    builder.text = old.text
    chats = {}
    for who, p in builder.plans.items():
        person = source(who)
        chats[who] = chat(old, who, person)
        p["asks"] = questions(who, p["topics"], chats[who], old.text[who], _recent(person))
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
    person, topics = source(who), {t["id"]: t for t in plan.plan(who)["topics"]}
    recent, kept = _recent(person), {r["id"]: r for r in saved["selection"] if r["result"] == "kept"}
    asked = saved["questions"]
    if len(asked) != sum(QUOTA.values()) or {q["id"] for q in asked} != set(kept) or len(kept) != len(asked):
        raise ValueError(f"Incomplete small D for {who}")
    if len({q["topic"] for q in asked}) != len(asked):
        raise ValueError("Two questions about one task")
    for q in asked:
        (owner,), checks = q["right"], kept[q["id"]]["checks"]
        at = datetime.fromisoformat(topics[q["topic"]]["at"])
        times = [datetime.fromisoformat(when[:16]) for when, _ in person["requests"].get(owner, [])]
        if (
            not times
            or any(not at <= when <= at + timedelta(minutes=plan.APART) for when in times)  # it did nothing else
            or max(times).isoformat(timespec="minutes") >= memory.turns(person["conversation"])[1][0]["at"]
            or panels.mentions(recent, owner)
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
