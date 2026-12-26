"""Build experiment D from a new conversation. The published A–C fixtures lack the early exchanges."""

from __future__ import annotations

import json
import random
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from evals.overload import jobs, make, models, panels, plan, recall, rehearse, replay

# Sample deliberately from both pending and acted-on work. The native prompt asks to drop completed items.
QUOTA = {"waiting": 5, "acted": 10}
BLOCK = 5
ACTION = """

These questions must require worker action. If the person is merely asking to see an earlier draft, to repeat
something already known or for advice that can be given directly, return "unclear". A request to check for
new messages, contact someone, or change a reminder requires worker action."""
JUDGES = (models.SONNET, models.OTHER)


def schedule(p: dict) -> None:
    """Turn every topic into a scripted exchange, with no overlapping timestamps or future probes in the chat."""
    rng = random.Random(f"chronology/{p['person']}")
    by_id = {}
    previous = None
    for t in p["topics"]:
        at = datetime.fromisoformat(t["at"])
        if previous:
            at = max(at, previous + timedelta(minutes=plan.APART))
        previous, t["at"] = at, at.isoformat(timespec="minutes")
        t["beat"] = "done" if t["who"] == "nobody" else rng.choices(["question", "draft", "waiting"], [48, 48, 4])[0]
        by_id[t["id"]] = t

    p["asks"] = [q for q in p["asks"] if q["kind"] == "return"]
    for number in range(1, plan.SETS + 1):
        batch = [q for q in p["asks"] if q["set"] == number]
        eligible = [q["topic"] for q in batch if by_id[q["topic"]]["who"] != "nobody"]
        waiting = set(rng.sample(eligible, min(10, len(eligible))))
        for q in batch:
            t = by_id[q["topic"]]
            if t["id"] in waiting:
                t["beat"] = "waiting"
                q["now"] = rng.choice(
                    [
                        "check the inbox for updates before sending that draft",
                        "check for a recent message that may change the draft, without sending yet",
                    ]
                )
            elif t["who"] != "nobody":
                t["beat"] = rng.choice(["question", "draft"])
                q["now"] = rng.choice(
                    ["check for a new email about this", "chase the same thread with a follow-up email"]
                )
            else:
                q["now"] = "ask to change or cancel the reminder"


def turns(topics: list[dict], texts: dict) -> list[dict]:
    scripted = []
    for t in topics:
        if t["id"] not in texts:
            raise ValueError(f"Missing {t['id']}. All {plan.TOPICS} exchanges are required before replay.")
        msg = texts[t["id"]]
        at = datetime.fromisoformat(t["at"])
        for said, back in (("text", "report"), ("reply", "second_report")):
            if msg[said].strip():
                scripted.append(
                    dict(
                        topic=t["id"],
                        text=msg[said],
                        report=make.addressed(msg[back]),
                        at=at.isoformat(timespec="minutes"),
                        back_at=(at + timedelta(minutes=2)).isoformat(timespec="minutes"),
                    )
                )
            at += timedelta(minutes=4)
    return scripted


def history_answer(body: dict) -> dict:
    """Plant list-dependent errors only in the scored probes. Otherwise the fake can exhaust the registry."""
    with patch.object(rehearse, "WRONG", {100_000: 0.0}):
        return rehearse.answer(body)


def replay_all(builder: make.Builder, simulated: bool) -> dict:
    tasks = []
    for who, p in builder.plans.items():
        script = turns(p["topics"], builder.text[who])
        signature = jobs.fingerprint(
            script, jobs.openpoke(), replay.settings(), models.HAIKU, models.SUMMARY_TOKENS, "D-replay-v1", simulated
        )
        checkpoint = builder.folder / f"{who}-{signature}.jsonl"
        given = dict(turns=script, checkpoint=str(checkpoint), signature=signature)
        tasks.append({"key": who, "input": given, "print": signature})
    rows = builder.paid(
        builder.folder / "chats.jsonl", tasks, replay.play, models.HAIKU, rehearse=history_answer if simulated else None
    )
    if len(rows) != len(tasks):
        raise ValueError("Incomplete chronological replay. Check the failed turn and resume make.")
    for task in tasks:
        replay.validate(rows[task["key"]], task["input"]["turns"])
    return rows


def owners(chat: dict) -> dict:
    """A topic belongs to the worker that actually received it, including handoffs triggered by reports."""
    by_topic, uses = {}, Counter()
    for topic, e in chat["episodes"].items():
        names = {n for turn in e["gave"] for n in turn["names"]}
        by_topic[topic] = names
        uses.update(names)
    return {
        k: n
        for k, names in by_topic.items()
        if len(names) == 1
        for n in names
        if n.strip() and uses[n] == 1 and n in chat["workers"]
    }


def stratum(t: dict) -> str:
    return "waiting" if t["beat"] == "waiting" else "acted"


def candidates(builder: make.Builder, chats: dict) -> dict:
    """Freeze question selection before asking what survived. Keep an audit of every attempted candidate."""
    selected, topics, exclusive = {}, {}, {}
    for who, p in builder.plans.items():
        chat = chats[who]
        total = len({n for n in chat["workers"] if n.strip()})
        if total < panels.SIZES[-1]:
            raise ValueError(f"{who} produced only {total} named workers. Cannot measure 1,000.")
        topics[who] = {t["id"]: t for t in p["topics"]}
        exclusive[who] = owners(chat)
        selected[who] = dict(
            person=who,
            today=builder.today(who),
            workers=chat["workers"],
            conversation=chat["conversation"],
            questions=[],
            selection=[],
        )

    for number in range(1, plan.SETS + 1):
        batch = {}
        for who, p in selected.items():
            need = Counter(QUOTA) - Counter(q["stratum"] for q in p["questions"])
            if need:
                batch[who] = [
                    q
                    for q in builder.plans[who]["asks"]
                    if q["set"] == number and need[stratum(topics[who][q["topic"]])]
                ]
        if not batch:
            break
        builder.later(number, batch)
        builder.check(number, batch, extra_instructions=ACTION)
        for who, asks in batch.items():
            p, chat = selected[who], chats[who]
            found = Counter(q["stratum"] for q in p["questions"])
            for q in asks:
                topic, qid = q["topic"], q["id"]
                t, e = topics[who][topic], chat["episodes"][topic]
                prior = builder.text[who][topic]
                status = stratum(t)
                text = builder.text[who].get(qid, {}).get("text")
                owner, checks = exclusive[who].get(topic), builder.checked.get(qid, {})
                cycles = sum(s["cutoff"] >= e["end"] for s in chat["summaries"])
                if not text:
                    reason = "missing question"
                elif any(checks[j]["answer"] != "same" or checks[j]["earlier"] != topic for j in JUDGES):
                    reason = "ambiguous or disagreement"
                elif not owner or e["reports"] != 1 + bool(prior["reply"].strip()):
                    reason = "incomplete or shared ownership"
                elif not cycles:
                    reason = "still in the recent window"
                elif panels.mentions(text, owner):
                    reason = "worker named by question"
                elif found[status] >= QUOTA[status]:
                    reason = "spare"
                else:
                    reason = "kept"
                    found[status] += 1
                    age = datetime.fromisoformat(p["today"]) - datetime.fromisoformat(t["at"])
                    p["questions"].append(
                        dict(
                            id=qid,
                            kind="return",
                            topic=topic,
                            text=text,
                            hint=q["hint"],
                            intent=q["now"],
                            right=[owner],
                            episode=e["raw"],
                            earlier=prior["text"],
                            status=t["beat"],
                            stratum=status,
                            age_days=age.days,
                            cycles=cycles,
                            start=e["start"],
                            end=e["end"],
                        )
                    )
                p["selection"].append(dict(id=qid, topic=topic, text=text, checks=checks, result=reason))
    for who, p in selected.items():
        (builder.folder / f"selection-{who}.json").write_text(json.dumps(p["selection"], indent=1))
        if Counter(q["stratum"] for q in p["questions"]) != QUOTA:
            raise ValueError(f"{who} has too few validated old tasks. See selection-{who}.json.")
    return selected


def build(ids: list[str], paid, home: Path, simulated: bool) -> None:
    builder = make.Builder(ids, paid, home / "build", home / "people", pin_writes=True)
    for p in builder.plans.values():
        schedule(p)
    builder.write(complete=True)
    chats = replay_all(builder, simulated)
    selected = candidates(builder, chats)
    prepare_memories(builder, selected, simulated)
    builder.ready.mkdir(parents=True, exist_ok=True)
    for who, person in selected.items():
        chat = chats[who]
        # Retain the complete source log and summary chain for offline provenance checks.
        person.update(
            replay={k: chat[k] for k in ("episodes", "cutoff", "summaries", "summary")},
            script=turns(builder.plans[who]["topics"], builder.text[who]),
            protocol=protocol(simulated),
        )
        validate(person, who, simulated)
        path = builder.ready / f"{who}.json"
        staged = path.with_suffix(".tmp")
        staged.write_text(json.dumps({"print": jobs.fingerprint(person), "person": person}, ensure_ascii=False))
        staged.replace(path)
        print(
            f"{who}: {len(chat['workers'])} workers, {len(chat['summaries'])} summaries, "
            f"{len(person['questions'])} historical returns frozen"
        )


def _verdict(packet: dict, model: str) -> dict:
    if models.Line.rehearse:
        # The stand-in writes the same content-free summary on every pass.
        vote = dict(id=packet["id"], retention="absent", summary=[], tail=[])
    else:
        vote = models.ask(_review_request(packet, model))
    recall.check(packet, vote)
    return {"vote": vote}


def _review_request(packet, model):
    return models.question(model, recall.INSTRUCTIONS, recall.prompt(packet), recall.SCHEMA)


def prepare_memories(builder: make.Builder, selected: dict, simulated: bool) -> None:
    """Check the summary without the probe or its answers. Neither review may change eligibility."""
    targets = {}
    for p in selected.values():
        for q in p["questions"]:
            targets[q["id"]] = q, p["conversation"]
            q["reviews"] = {}
    for judge in JUDGES:
        tasks = []
        for key, (q, conversation) in targets.items():
            packet = recall.review(conversation, q["episode"], q["right"][0])
            signature = jobs.fingerprint(models.outgoing(_review_request(packet, judge)), simulated)
            tasks.append({"key": key, "input": dict(packet=packet, model=judge), "print": signature})
        rows = builder._all(f"retention-{JUDGES.index(judge)}", tasks, _verdict, judge, make.ROUNDS)
        for key, row in rows.items():
            targets[key][0]["reviews"][judge] = row["vote"]

    tasks, destinations = [], {}
    for p in selected.values():
        p["views"] = {}
        for q in p["questions"]:
            q["assessment"] = recall.assess(p["conversation"], **_member(q))
            q["retention"] = q["assessment"]["retention"]
        for key, group in groups(p):
            given = dict(conversation=p["conversation"], members=[_member(q) for q in group], model=models.HAIKU)
            tasks.append(
                {"key": key, "input": given, "print": jobs.fingerprint(given, Path(recall.__file__).read_text())}
            )
            destinations[key] = p["views"]
    for key, row in builder._all("memories", tasks, recall.variants, models.HAIKU, make.ROUNDS).items():
        destinations[key][key] = {k: v for k, v in row.items() if k not in ("key", "print", "used")}


def _member(q: dict) -> dict:
    return dict(episode=q["episode"], owner=q["right"][0], reviews=[q["reviews"][j] for j in JUDGES])


def groups(person: dict):
    """Five different correct answers for the very same history and list. Group without using retention."""
    for stratum in QUOTA:
        members = [q for q in person["questions"] if q["stratum"] == stratum]
        if len(members) != QUOTA[stratum] or len(members) % BLOCK:
            raise ValueError("Incomplete shared memory group")
        for i in range(0, len(members), BLOCK):
            group = sorted(members[i : i + BLOCK], key=lambda q: q["start"])
            yield group[0]["id"], group


def protocol(simulated: bool) -> dict:
    return dict(
        version=2,
        code=jobs.openpoke(),
        model=models.HAIKU,
        summaries=list(replay.settings()),
        reviewer_prompt=jobs.fingerprint(ACTION, recall.INSTRUCTIONS, recall.SCHEMA),
        simulated=simulated,
    )


def validate(person: dict, who: str, simulated: bool) -> None:
    """Recheck the replay, eligibility, owner, interventions and counts before creating any scored trials."""
    if person["person"] != who or person["protocol"] != protocol(simulated):
        raise ValueError(f"Incompatible D replay for {who}. Check the model, code, mode and summary settings.")
    chat = {**person["replay"], "conversation": person["conversation"], "workers": person["workers"]}
    script, questions = person["script"], person["questions"]
    replay.validate(chat, script)
    p = plan.plan(who)
    schedule(p)
    topics = {t["id"]: t for t in p["topics"]}
    asks = {a["id"]: a for a in p["asks"]}
    every = [t["id"] for t in p["topics"] for _ in range(1 + (t["beat"] in ("question", "draft")))]
    if (
        [s["topic"] for s in script] != every
        or sum(bool(n.strip()) for n in chat["workers"]) < panels.SIZES[-1]
        or len(chat["workers"]) != len(set(chat["workers"]))
    ):
        raise ValueError("D requires the complete chronological script and at least 1,000 distinct workers")
    today = datetime.fromisoformat(person["today"])
    if today != datetime.fromisoformat(p["topics"][-1]["at"]) + timedelta(hours=2):
        raise ValueError("Probe clock differs from the plan")
    initial = {}
    for turn in script:
        topic = turn["topic"]
        at = datetime.fromisoformat(topics[topic]["at"]) + timedelta(minutes=4 if topic in initial else 0)
        if (
            datetime.fromisoformat(turn["at"]) != at
            or not turn["report"].strip()
            or datetime.fromisoformat(turn["back_at"]) != at + timedelta(minutes=2)
        ):
            raise ValueError("Episode timing or report differs from plan")
        initial.setdefault(topic, turn["text"])
    kept = {r["id"]: r for r in person["selection"] if r["result"] == "kept"}
    if (
        Counter(q["stratum"] for q in questions) != QUOTA
        or Counter(q["id"] for q in questions) != Counter(kept.keys())
        or len({q["topic"] for q in questions}) != len(questions)
    ):
        raise ValueError("Incomplete or duplicate D cohort")
    exclusive = owners(chat)
    for q in questions:
        topic, qid = q["topic"], q["id"]
        t, e, audit = topics[topic], chat["episodes"][topic], kept[qid]
        owner = exclusive.get(topic)
        checks = audit["checks"]
        cycles = sum(s["cutoff"] >= e["end"] for s in chat["summaries"])
        if (
            not owner
            or q["right"] != [owner]
            or not q["text"].strip()
            or panels.mentions(q["text"], owner)
            or q["kind"] != "return"
            or t["beat"] != q["status"]
            or q["stratum"] != stratum(t)
            or q["age_days"] != (today - datetime.fromisoformat(t["at"])).days
            or q["hint"] != asks[qid]["hint"]
            or asks[qid]["topic"] != topic
            or q["episode"] != e["raw"]
            or q["earlier"] != initial[topic]
            or e["reports"] != 1 + (t["beat"] in ("draft", "question"))
            or not cycles
            or q["cycles"] != cycles
            or (q["start"], q["end"]) != (e["start"], e["end"])
            or audit["text"] != q["text"]
            or audit["topic"] != topic
            or any(checks[j]["answer"] != "same" or checks[j]["earlier"] != topic for j in JUDGES)
            or q["intent"] != asks[qid]["now"]
            or q["assessment"] != recall.assess(person["conversation"], **_member(q))
            or q["retention"] != q["assessment"]["retention"]
        ):
            raise ValueError(f"{qid} is not a verified historical return")
    for key, group in groups(person):
        recall.validate(person["conversation"], [_member(q) for q in group], person["views"][key])
