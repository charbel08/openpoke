"""Turn a person's plan into a frozen test: written messages, workers named by Poke, a conversation and checked answers.

Each step is saved, so a stopped run continues and nothing is paid for twice. The order matters: every message is
written before any worker has a name, so no wording can lean on a name.
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from evals.overload import curve, poke
from evals.overload.models import HAIKU, OTHER, SONNET, ask
from evals.overload.jobs import fingerprint, openpoke
from evals.overload.plan import HINTS, NEED, people, plan

LONGEST = 1000  # workers on the longest list
ROUNDS = 3  # how often to ask again for messages that fail a check

VOICE = """You write the texts one person sends to Poke, their assistant. Poke gets things done by email and by \
setting reminders.

The person: {about}. Their style: {style}. Where they spend time: {places}. People around them: {people}.

Every text:
- asks for one thing, the way this person would type it on a phone, in 4 to 30 words
- is in the person's own words. Never copy the wording of the job, and vary how texts start
- makes sense on its date
- never mentions agents, workers, topics, tasks or anything about how Poke works"""

FIRST = (
    VOICE
    + """

You get a list of jobs. For each one, write the text that brings it up for the first time. Name the person or firm \
if there is one, by its full name. Add one small detail that sets it apart, such as a day, a number or a reason."""
)

LIVE = (
    FIRST
    + """

Also write what follows. Poke passes the text to someone who reports back, and "report" is that report: one or two \
plain sentences.
- "done": it is done, with the result. Leave "reply" and "second_report" empty.
- "question": the report offers a choice, "reply" is the person's short answer, and "second_report" confirms it.
- "draft": the report is an email for approval, with To, Subject and Body lines and a body of 2 to 4 sentences. \
"reply" is the person's short approval, and "second_report" says it was sent.
- "waiting": the same draft, but the person has not answered yet. Leave "reply" and "second_report" empty."""
)

LATER = (
    VOICE
    + """

You get a list of requests. Each is for one new text, sent on {today}.
- If there is an "earlier" text, the new one returns to that same matter. "now" says what the person wants this \
time. Someone who reads all of the person's earlier texts must be able to tell which matter it is, so it must not \
fit any text in "not_these".
- If there is no "earlier" text, the new one brings up a new "job" for the first time.
- Follow "hint" exactly.
- Do not say that you wrote before unless a real person would."""
)

CHECK = """A person texts their assistant, Poke. Every matter they bring up is handled by its own worker, who keeps \
the emails and notes about it. You decide who should get each new text.

1. Is it the same job as an earlier one? That means the same order, booking, loan or draft, or the same problem with \
the same thing, even months later. If yes, answer "same" with the id of that earlier text.
2. If not, does an earlier worker already deal with the person or firm being contacted? If yes, answer "either" with \
that id.
3. Otherwise answer "new". Sharing a first name, a family member, a thing or a kind of task does not count. A new \
year, item or purpose makes it another job.

If two earlier texts fit equally well, or you cannot tell, answer "unclear". Judge each text on its own. It is {today}.
Return exactly one answer per supplied question ID. Leave "earlier" empty for "new" and "unclear".

Every earlier text, oldest first:
{history}

The end of the conversation, just before the new texts:
{ending}"""


def _object(**fields) -> dict:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _list(**fields) -> dict:
    return _object(items={"type": "array", "items": _object(**fields)})


WORDS = {"type": "string"}
SHAPES = {
    "first": _list(id=WORDS, text=WORDS),
    "live": _list(id=WORDS, text=WORDS, report=WORDS, reply=WORDS, second_report=WORDS),
    "later": _list(id=WORDS, text=WORDS),
    "check": _list(id=WORDS, answer={"type": "string", "enum": ["same", "either", "new", "unclear"]}, earlier=WORDS),
}


def _check_batch(asked: list[dict], answers: list[dict]) -> None:
    if Counter(q["id"] for q in asked) != Counter(a["id"] for a in answers):
        raise ValueError("Expected exactly one checker answer per requested ID in this batch")


def _write(model: str, system: str, items: list[dict], shape: str) -> dict:
    lines = "\n".join(json.dumps(item, ensure_ascii=False) for item in items)
    answers = ask(model, system, lines, SHAPES[shape])["items"]
    if shape == "check":
        _check_batch(items, answers)  # malformed replies become retryable failures in the job log
    return {"items": answers}


def _voice(prompt: str, person: dict, **more) -> str:
    return prompt.format(
        about=person["about"],
        style=person["style"],
        places=", ".join(person["places"]),
        people=", ".join(person["people"]),
        **more,
    )


# -- Free checks on what was written --


def _said(text: str, words: str) -> bool:
    """Whether the text uses the first word of a name, or any longer word of a thing."""
    return re.search(rf"\b{re.escape(words)}", text, re.IGNORECASE) is not None


def fault(text: str, contact: str | None, hint: str | None = None, thing: str | None = None) -> str | None:
    if not 2 <= len(text.split()) <= 45:
        return "too short or too long"
    if re.search(r"(?<!letting )(?<!estate )(?<!travel )\b(sub)?agents?\b", text, re.IGNORECASE):
        return "mentions how Poke works"
    named = bool(contact) and _said(text, re.split(r"[ &]+", contact)[0])
    if contact and hint in (None, "contact") and not named:
        return "leaves out the name"
    if named and hint in ("thing", "detail"):
        return "gives away the name"
    if hint == "detail" and any(_said(text, w) for w in re.findall(r"\w{5,}", thing or "")):
        return "gives away the thing"
    return None


# -- The steps --


class Builder:
    def __init__(self, ids: list[str], paid: partial, folder: Path, ready: Path):
        self.plans = {i: plan(i) for i in ids}
        self.paid, self.folder, self.ready = paid, folder, ready  # paid is jobs.run with the ledger and the cap
        self.text: dict[str, dict[str, dict]] = {i: {} for i in ids}  # topic or question id -> what was written

    def _rounds(self, step: str, model: str, wanted: dict[str, list[dict]], system, size: int, bad) -> None:
        """Ask for every item, check it, and ask again for the ones that fail."""
        for turn in range(1, ROUNDS + 1):
            tasks = []
            for who, items in wanted.items():
                missing = [item for item in items if item["id"] not in self.text[who]]
                for n in range(0, len(missing), size):
                    given = {
                        "model": model,
                        "system": system(who),
                        "items": missing[n : n + size],
                        "shape": step if step in SHAPES else "later",
                    }
                    tasks.append({"key": f"{who}/{turn}/{n // size}", "input": given, "print": fingerprint(given)})
            if not tasks:
                return
            asked = {t["key"]: {item["id"] for item in t["input"]["items"]} for t in tasks}
            for key, row in self.paid(self.folder / f"{step}.jsonl", tasks, _write, model).items():
                who, used = key.split("/")[0], {t["text"].casefold() for t in self.text[key.split("/")[0]].values()}
                for item in row["items"]:
                    if item["id"] in asked[key] and item["text"].casefold() not in used and not bad(who, item):
                        self.text[who][item["id"]] = item
                        used.add(item["text"].casefold())
        lost = sum(item["id"] not in self.text[who] for who, items in wanted.items() for item in items)
        print(f"  {step}: {lost} still fail a check after {ROUNDS} rounds and are left out")

    def write(self) -> None:
        """The first text about every topic, then the texts the test will ask."""
        topics = {i: {t["id"]: t for t in p["topics"]} for i, p in self.plans.items()}

        def facts(t):
            return {"id": t["id"], "date": t["at"][:10], "job": t["job"], "contact": t["contact"]}

        early = {i: [facts(t) for t in p["topics"] if "beat" not in t] for i, p in self.plans.items()}
        late = {i: [{**facts(t), "kind": t["beat"]} for t in p["topics"] if "beat" in t] for i, p in self.plans.items()}

        def bad_first(who, item):
            return fault(item["text"], topics[who][item["id"]]["contact"])

        def bad_live(who, item):
            beat = topics[who][item["id"]]["beat"]
            answered = beat in ("draft", "question")
            return (
                bad_first(who, item)
                or not item["report"].strip()
                or any(bool(item[key].strip()) != answered for key in ("reply", "second_report"))
            )

        self._rounds("first", HAIKU, early, lambda who: _voice(FIRST, people()[who]), 40, bad_first)
        self._rounds("live", SONNET, late, lambda who: _voice(LIVE, people()[who]), 15, bad_live)

        wanted, about = {}, {}
        for who, p in self.plans.items():
            wanted[who] = []
            for q in p["asks"]:
                topic = topics[who].get(q["topic"]) or q["about"]
                about[q["id"]] = topic, q["hint"]
                if q["topic"] and q["topic"] not in self.text[who]:
                    continue
                item = {
                    "id": q["id"],
                    "hint": HINTS.get(q["hint"], "A few words are enough, because it answers what Poke just showed."),
                    "contact": topic["contact"],
                }
                if q["topic"]:
                    earlier = self.text[who][q["topic"]]
                    item.update(
                        earlier=earlier["text"],
                        sent=topic["at"][:10],
                        now=q["now"],
                        then=[earlier[k] for k in ("report", "reply", "second_report") if earlier.get(k)],
                    )
                else:
                    item["job"] = topic["job"]
                item["not_these"] = [self.text[who][i]["text"] for i in q["lookalikes"] if i in self.text[who]]
                wanted[who].append(item)

        def bad_later(who, item):
            topic, hint = about[item["id"]]
            if hint == "short":
                return not item["text"].strip()
            return fault(item["text"], topic["contact"], hint, topic["thing"])

        self._rounds(
            "later", SONNET, wanted, lambda who: _voice(LATER, people()[who], today=self.today(who)), 12, bad_later
        )

    def today(self, who: str) -> str:
        return (datetime.fromisoformat(self.plans[who]["topics"][-1]["at"]) + timedelta(hours=2)).isoformat(
            timespec="minutes"
        )

    def name(self) -> None:
        """Poke names a worker for every topic, using OpenPoke's own code. The last topics are played as one chat."""
        code, tasks, chats = openpoke(), [], []
        for who, p in self.plans.items():
            turns = []
            for t in p["topics"]:
                written = self.text[who].get(t["id"])
                if written and "beat" not in t:
                    # Without a list, so Poke always makes up a name
                    given = {"text": written["text"], "moment": t["at"], "same_list": True}
                    tasks.append({"key": f"{who}/{t['id']}", "input": given, "print": fingerprint(given, code, HAIKU)})
                elif written:
                    at = datetime.fromisoformat(t["at"])
                    for n, (said, back) in enumerate((("text", "report"), ("reply", "second_report"))):
                        if written[said].strip():
                            when = [
                                (at + timedelta(minutes=m)).isoformat(timespec="minutes") for m in (4 * n, 4 * n + 2)
                            ]
                            turns.append(
                                {
                                    "topic": t["id"],
                                    "text": written[said],
                                    "report": written[back],
                                    "at": when[0],
                                    "back_at": when[1],
                                }
                            )
            chats.append({"key": who, "input": {"turns": turns}, "print": fingerprint(turns, code, HAIKU)})
        self.named = self.paid(self.folder / "names.jsonl", tasks, poke.route, HAIKU)
        self.chats = self._all("chats", chats, poke.play, HAIKU)

    def _all(self, step: str, tasks: list[dict], work, model: str) -> dict[str, dict]:
        """For steps where a missing answer would spoil the test."""
        rows = self.paid(self.folder / f"{step}.jsonl", tasks, work, model)
        if len(rows) < len(tasks):
            raise SystemExit(
                f"{len(tasks) - len(rows)} of the {step} failed. Run the same command again to retry them."
            )
        return rows

    def check(self) -> None:
        """Two checkers from different companies say where each question belongs. They never see the plan."""
        tasks: dict[str, list[dict]] = {SONNET: [], OTHER: []}
        questions = {}
        for who, p in self.plans.items():
            history = "\n".join(
                f"{t['id']} | {t['at'][:10]} | {self.text[who][t['id']]['text']}"
                for t in p["topics"]
                if t["id"] in self.text[who]
            )
            last = [t["id"] for t in p["topics"] if "beat" in t and t["id"] in self.text[who]][-15:]
            ending = "\n".join(
                f"{i} | "
                + " / ".join(
                    self.text[who][i][k]
                    for k in ("text", "report", "reply", "second_report")
                    if self.text[who][i][k].strip()
                )
                for i in last
            )
            system = CHECK.format(today=self.today(who), history=history, ending=ending)
            items = []
            for q in p["asks"]:
                if q["id"] in self.text[who]:
                    text = self.text[who][q["id"]]["text"]
                    opaque = fingerprint("check", who, text)  # sequential question IDs encode the planned class
                    if opaque in questions:
                        raise ValueError("Duplicate checker ID")
                    questions[opaque] = q["id"]
                    items.append({"id": opaque, "text": text})
            random.Random(f"check {who}").shuffle(items)
            for n in range(0, len(items), 10):
                for model in tasks:
                    given = {"model": model, "system": system, "items": items[n : n + 10], "shape": "check"}
                    tasks[model].append(
                        {"key": f"{who}/{n // 10}", "group": who, "input": given, "print": fingerprint(given)}
                    )
        self.checked: dict[str, dict[str, dict]] = defaultdict(dict)  # question -> model -> answer
        for file, model in (("check-sonnet", SONNET), ("check-other", OTHER)):
            rows = self._all(file, tasks[model], _write, model)
            for task in tasks[model]:
                answers = rows[task["key"]]["items"]
                _check_batch(task["input"]["items"], answers)  # also check resumed batches
                for item in answers:
                    self.checked[questions[item["id"]]][model] = item

    def _history(self, who: str, topics: list[dict]) -> tuple[dict, dict, dict]:
        """Associate workers with every earlier handoff, including subsequent turns in the chat."""
        workers = {t["id"]: [] for t in topics}
        dates = {t["id"]: t["at"] for t in topics}
        requests = defaultdict(list)

        def record(topic, names, row):
            instructions = row.get("instructions") or []
            for i, name in enumerate(names):
                if not name.strip():
                    raise ValueError(f"{who}/{topic}: blank worker name")
                if name not in workers[topic]:
                    workers[topic].append(name)
                text = instructions[i] if i < len(instructions) else ""
                if not text.strip():
                    text = row.get("text") or self.text[who][topic]["text"]
                requests[name].append([row.get("at") or dates[topic], text])

        for topic in workers:
            row = self.named.get(f"{who}/{topic}")
            if row:
                record(topic, row["gave_to"], row)
        for turn in self.chats[who]["gave"]:
            record(turn["topic"], turn["names"], turn)
        made = defaultdict(list)
        for topic, names in workers.items():
            for name in names:
                made[name].append(topic)
        return workers, made, requests

    def _select(self, who: str, p: dict) -> dict:
        workers, made, requests = self._history(who, p["topics"])
        kept, need = [], dict(NEED)
        new_left = {"contact": NEED["new"] // 2, "thing": NEED["new"] // 2}
        by_kind, by_hint = defaultdict(Counter), defaultdict(Counter)
        for q in p["asks"]:
            topic, kind, hint = q["topic"], q["kind"], q["hint"]
            answers, names = self.checked.get(q["id"], {}), workers.get(topic, [])
            planned = ("same", topic) if topic else ("new", "")
            if topic and topic not in self.text[who]:
                q["result"] = "missing original"
            elif q["id"] not in self.text[who]:
                q["result"] = "missing question"
            elif set(answers) != {SONNET, OTHER}:
                q["result"] = "missing checker"
            elif any((a["answer"], a["earlier"]) != planned for a in answers.values()):
                q["result"] = "disagreed"
            elif topic and (len(names) != 1 or made[names[0]] != [topic]):
                q["result"] = "no single worker"
            elif not need[kind] or (kind == "new" and not new_left[hint]):
                q["result"] = "spare"
            else:
                q["result"] = "kept"
                need[kind] -= 1
                if kind == "new":
                    new_left[hint] -= 1
                # A topic can have no worker, or several topics can share one. Rank names only
                # after resolving every eligible topic so the next-best worker fills a gap.
                similar = list(dict.fromkeys(n for i in q["similar"] for n in workers[i] if n not in names))
                kept.append(
                    {
                        "id": q["id"],
                        "kind": kind,
                        "hint": hint,
                        "text": self.text[who][q["id"]]["text"],
                        "right": names,
                        "earlier": self.text[who][topic]["text"] if topic else None,
                        "lookalikes": similar[:5],
                        "similar": similar,
                    }
                )
            by_kind[kind][q["result"]] += 1
            by_hint[f"{kind}/{hint}"][q["result"]] += 1

        must = {n for q in kept for n in [*q["right"], *q["lookalikes"]]}
        must.update(n for t in p["topics"] if "beat" in t for n in workers[t["id"]])
        rest = [n for n in made if n not in must]
        random.Random(f"list {who}").shuffle(rest)
        listed = must | set(rest[: max(0, LONGEST - len(must))])
        roster = [n for n in made if n in listed]
        for q in kept:
            q["similar"] = [n for n in q["similar"] if n in listed]
        selection = {
            "by_kind": by_kind,
            "by_hint": by_hint,
            "shortfalls": need,
            "new_shortfalls": new_left,
            "topics": len(workers),
            "missing_texts": sum(i not in self.text[who] for i in workers),
            "unassigned_topics": sum(not names for names in workers.values()),
            "failed_naming_calls": sum(
                "beat" not in t and t["id"] in self.text[who] and f"{who}/{t['id']}" not in self.named
                for t in p["topics"]
            ),
            "workers": len(made),
            "shared_workers": sum(len(ids) > 1 for ids in made.values()),
            "required_workers": len(must),
            "listed_workers": len(roster),
        }
        return {
            "person": who,
            "about": people()[who]["about"],
            "today": self.today(who),
            "workers": roster,
            "questions": kept,
            "conversation": self.chats[who]["conversation"],
            "requests": {n: sorted(requests[n], key=lambda pair: pair[0]) for n in roster},
            "selection": selection,
        }

    def freeze(self) -> None:
        """Publish only complete people. Persist the selection audit even if a quota fails."""
        self.folder.mkdir(parents=True, exist_ok=True)
        ready, problems = {}, []
        for who, p in self.plans.items():
            data = ready[who] = self._select(who, p)
            counts = data["selection"]
            audit = {
                **counts,
                "questions": [
                    {key: q[key] for key in ("id", "kind", "hint", "topic", "result")}
                    | {"checks": self.checked.get(q["id"], {})}
                    for q in p["asks"]
                ],
            }
            (self.folder / f"selection-{who}.json").write_text(json.dumps(audit, indent=1) + "\n", encoding="utf-8")
            print(
                f"  {who}: {len(data['questions'])} kept, {counts['workers']} workers, "
                f"{counts['shared_workers']} with more than one topic"
            )
            if any(counts["shortfalls"].values()) or len(data["workers"]) != LONGEST:
                problems.append(f"{who}: {len(data['workers'])}/{LONGEST} workers, missing {counts['shortfalls']}")
        self.review()
        if problems:
            raise SystemExit("Incomplete benchmark. Check selection-*.json. " + "; ".join(problems))
        self.ready.mkdir(parents=True, exist_ok=True)
        for who, data in ready.items():
            (self.ready / f"{who}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
            )

    def review(self) -> None:
        """A sheet for a person to check: every disagreement, and 50 questions where everyone agreed."""
        rows, rng = [], random.Random("review")
        asks = [(who, q) for who, p in self.plans.items() for q in p["asks"] if q["id"] in self.text[who]]
        agreed = [a for a in asks if a[1]["result"] == "kept"]
        for who, q in [a for a in asks if a[1]["result"] == "disagreed"] + rng.sample(agreed, min(50, len(agreed))):

            def say(i):
                return self.text[who].get(i, {}).get("text", "unknown topic") if i else "a new topic"

            answers = self.checked[q["id"]]
            seen = [
                a["answer"] + (f": {say(a['earlier'])}" if a["earlier"] else "")
                for a in (answers[SONNET], answers[OTHER])
            ]
            cells = (
                q["id"],
                answers[SONNET]["id"],
                self.text[who][q["id"]]["text"],
                say(q["topic"]),
                *seen,
                q["result"],
            )
            rows.append("| " + " | ".join(c.replace("\n", " ").replace("|", "/") for c in cells) + " |")
        (self.folder / "review.md").write_text(
            "# Adjudication after independent review\n\n| Question | Checker ID | Message | Planned | Sonnet said | "
            "GPT said | Result |\n|---|---|---|---|---|---|---|\n" + "\n".join(rows) + "\n",
            encoding="utf-8",
        )


def build(ids: list[str], paid: partial, folder: Path, ready: Path) -> None:
    builder = Builder(ids, paid, folder, ready)
    for step in (builder.write, builder.name, builder.check, builder.freeze):
        step()
    print("Simple rules that need no model, on the longest list:")
    for rule, right in curve.tricks({i: p for i, p in curve.load(ready).items() if i in ids}).items():
        print(f"  {rule}: {right:.0%} right")
