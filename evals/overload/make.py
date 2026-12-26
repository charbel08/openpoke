"""Turn a person's plan into a frozen test: written messages, workers named by Poke, a conversation and checked answers.

Each step is saved, so a stopped run continues and nothing is paid for twice. The writers never see a worker's name, so
no wording can lean on one.
"""

from __future__ import annotations

import json
import random
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from evals.overload import curve, memory, padding, panels, poke
from evals.overload.models import HAIKU, OTHER, SONNET, SUMMARY_TOKENS, ask, outgoing, question
from evals.overload.jobs import HISTORY_VERSION, fingerprint, openpoke
from evals.overload.plan import HINTS, NEED, SETS, people, plan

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

Also write what follows. Poke passes the text to someone who reports back, and "report" is exactly what they send.
- "done": one or two plain sentences saying it is done, with the result. Leave "reply" and "second_report" empty.
- "question": one or two plain sentences that offer a choice, with any price. Nothing is booked, ordered or sent \
yet. "reply" is the person's short answer and tells them to go ahead with it, and "second_report" confirms it.
- "draft": an email that needs the person's approval before it is sent. "report" is the whole email, word for word, so \
that they can read it. Never just say that an email was drafted. Always use this layout:
To: who it is for
Subject: what it is about

The email itself, in 2 to 4 sentences.
"reply" is the person's short approval, and "second_report" says in one sentence that it was sent.
- "waiting": a whole email in the same layout, but the person has not answered yet. Leave "reply" and \
"second_report" empty."""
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


def _request(model: str, system: str, items: list[dict], shape: str) -> dict:
    return question(model, system, "\n".join(json.dumps(item, ensure_ascii=False) for item in items), SHAPES[shape])


def _task(key: str, given: dict, **more) -> dict:
    """The saved answer to this counts only while everything that is sent stays the same."""
    return {"key": key, "input": given, "print": fingerprint(outgoing(_request(**given))), **more}


def _write(model: str, system: str, items: list[dict], shape: str) -> dict:
    answers = ask(_request(model, system, items, shape))["items"]
    if shape == "check":
        _check_batch(items, answers)  # malformed replies become retryable failures in the job log
    return {"items": answers}


def _group(question: dict) -> str:
    """New topics that name a firm and ones that don't are counted separately, so that half name nobody."""
    return f"new/{question['hint']}" if question["kind"] == "new" else question["kind"]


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


EMAIL = re.compile(r"\bTo:\s*\S.*?\bSubject:\s*\S.*?(?:\bBody:|\n)(.+)", re.IGNORECASE | re.DOTALL)


def unfinished(item: dict, beat: str) -> str | None:
    """What a recent task still lacks. OpenPoke's workers send the whole draft and Poke has to show it, so a report that
    only says an email was drafted would leave the person approving something they never saw."""
    if not item["report"].strip():
        return "has no report"
    if any(bool(item[key].strip()) != (beat in ("draft", "question")) for key in ("reply", "second_report")):
        return "has a reply where there should be none, or the other way round"
    if beat in ("draft", "waiting"):
        email = EMAIL.search(item["report"])
        if not email or len(email[1].split()) < 8:
            return "has no email to approve"
    return None


def addressed(report: str) -> str:
    """A draft with an email address after the name. Without one, Poke promises to wait for the address, and then has to
    admit that the email went out anyway. No real firm can own a .example address."""

    def add(line):
        plain = unicodedata.normalize("NFKD", line[2]).encode("ascii", "ignore").decode().lower()
        return f"{line[1]}{line[2].rstrip()} (hello@{re.sub('[^a-z0-9]', '', plain)}.example)"

    return re.sub(r"\A(\s*To: *)([^\n@]+)(?=\n)", add, report)


# -- The steps --


class Builder:
    def __init__(self, ids: list[str], paid: partial, folder: Path, ready: Path, *, pin_writes: bool = False):
        self.plans = {i: plan(i) for i in ids}
        self.paid, self.folder, self.ready = paid, folder, ready  # paid is jobs.run with the ledger and the cap
        self.pin_writes = pin_writes
        self.text: dict[str, dict[str, dict]] = {i: {} for i in ids}  # topic or question id -> what was written
        self.checked: dict[str, dict[str, dict]] = defaultdict(dict)  # question -> model -> answer
        self.asked: dict[str, list[dict]] = {i: [] for i in ids}  # the questions that were needed so far
        self.filler: dict[str, dict[str, dict]] = defaultdict(dict)  # how much filler each page needs

    def _rounds(self, step: str, model: str, wanted: dict[str, list[dict]], system, size: int, bad, retry=None) -> None:
        """D freezes the accepted texts before replay or checking, including those from fallback calls.

        The individual job log can only cache successes. On its own it would retry an earlier failed call,
        potentially replacing a valid fallback and invalidating an entire paid conversation.
        """
        passes = [(system, size)] + ([retry] if retry else [])
        pending, pins, retries = dict(wanted), {}, {}
        if self.pin_writes:
            shape = step if step in SHAPES else "later"
            for who, items in wanted.items():
                if not items:
                    continue
                requests = [(n, outgoing(_request(model, prompt(who), items, shape))) for prompt, n in passes]
                stamp = fingerprint(step, who, ROUNDS, requests, self.text[who])
                path = self.folder / "pins" / f"{step}-{stamp}.json"
                if not path.exists():
                    pins[who] = path, stamp
                    path = path.with_suffix(".partial")
                    if not path.exists():
                        continue
                saved = json.loads(path.read_text(encoding="utf-8"))
                accepted = saved["items"]
                if who in pins:
                    retries[who] = saved["retry"]
                    stamp = fingerprint(stamp, retries[who])
                if saved["print"] != fingerprint(stamp, accepted) or set(accepted) != {item["id"] for item in items}:
                    raise ValueError(f"Invalid frozen writer batch: {path}")
                used = {t["text"].casefold() for t in self.text[who].values()}
                for key, item in accepted.items():
                    if item is None and (shape == "later" or who in retries):
                        continue
                    if not item or item["id"] != key or item["text"].casefold() in used or bad(who, item):
                        raise ValueError(f"Invalid frozen writer item {key}: {path}")
                    used.add(item["text"].casefold())
                self.text[who].update({k: v for k, v in accepted.items() if v is not None})
                if who not in retries:
                    del pending[who]

        for prompt, n in passes:

            def instruction(who, prompt=prompt):
                # A rejected, but well-formed answer remains cached. Give only the gaps a fresh request on resume.
                suffix = f"\nRetry {retries[who]}: rewrite the missing exchanges in full." if who in retries else ""
                return prompt(who) + suffix

            self._generate(step, model, pending, instruction, n, bad)
        for who, (path, stamp) in pins.items():
            accepted = {item["id"]: self.text[who].get(item["id"]) for item in wanted[who]}
            record = dict(items=accepted)
            if step in ("first", "live") and None in accepted.values():
                path = path.with_suffix(".partial")
                record["retry"] = retries.get(who, 0) + 1
                stamp = fingerprint(stamp, record["retry"])
            record["print"] = fingerprint(stamp, accepted)
            path.parent.mkdir(parents=True, exist_ok=True)
            staged = path.with_suffix(".tmp")
            staged.write_text(json.dumps(record), encoding="utf-8")
            staged.replace(path)

    def _generate(self, step: str, model: str, wanted: dict[str, list[dict]], system, size: int, bad) -> None:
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
                    tasks.append(_task(f"{who}/{turn}/{n // size}", given))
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

    def write(self, *, complete: bool = False) -> None:
        """The first text about every topic."""
        topics = {i: {t["id"]: t for t in p["topics"]} for i, p in self.plans.items()}

        def facts(t):
            return {"id": t["id"], "date": t["at"][:10], "job": t["job"], "contact": t["contact"]}

        early = {i: [facts(t) for t in p["topics"] if "beat" not in t] for i, p in self.plans.items()}
        late = {i: [{**facts(t), "kind": t["beat"]} for t in p["topics"] if "beat" in t] for i, p in self.plans.items()}

        def bad_first(who, item):
            return fault(item["text"], topics[who][item["id"]]["contact"])

        def bad_live(who, item):
            return bad_first(who, item) or unfinished(item, topics[who][item["id"]]["beat"])

        self._rounds("first", HAIKU, early, lambda who: _voice(FIRST, people()[who]), 40, bad_first)
        extra = None
        if complete:
            # A continuous replay cannot skip a missing episode. Retry only the gaps, in smaller batches.
            retry = LIVE + "\nCheck each name and include the complete email for every draft, even when waiting."
            extra = (lambda who: _voice(retry, people()[who]), 4)
        self._rounds("live", SONNET, late, lambda who: _voice(LIVE, people()[who]), 15, bad_live, retry=extra)

    def ask(self) -> None:
        """Write and check the questions. Whoever is still short gets the next set, for only the kinds that are missing."""
        for number in range(1, SETS + 1):
            new = {}
            for who, p in self.plans.items():
                found = self._select(who, p)["selection"]
                enough = found["workers"] >= LONGEST  # without a full list there is no test, so don't pay for questions
                new[who] = [q for q in p["asks"] if enough and q["set"] == number and found["missing"][_group(q)]]
                self.asked[who] += new[who]
            if not any(new.values()):
                return
            print(f"Questions, set {number}, for {sum(map(bool, new.values()))} people")
            self.later(number, new)
            self.check(number, new)

    def later(self, number: int, new: dict[str, list[dict]]) -> None:
        """The texts the test will ask."""
        topics = {i: {t["id"]: t for t in p["topics"]} for i, p in self.plans.items()}
        wanted, about = {}, {}
        for who, asks in new.items():
            wanted[who] = []
            for q in asks:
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
                item["not_these"] = [self.text[who][i]["text"] for i in q["similar"][:5] if i in self.text[who]]
                wanted[who].append(item)

        def bad_later(who, item):
            topic, hint = about[item["id"]]
            if hint == "short":
                return not item["text"].strip()
            return fault(item["text"], topic["contact"], hint, topic["thing"])

        self._rounds(
            f"later-{number}",
            SONNET,
            wanted,
            lambda who: _voice(LATER, people()[who], today=self.today(who)),
            12,
            bad_later,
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
                    given = {"text": written["text"], "moment": t["at"], "same_list": True, "scored": False}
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
                                    "report": addressed(written[back]),
                                    "at": when[0],
                                    "back_at": when[1],
                                }
                            )
            chats.append(
                {"key": who, "input": {"turns": turns}, "print": fingerprint(turns, code, HAIKU, SUMMARY_TOKENS)}
            )
        self.named = self.paid(self.folder / "names.jsonl", tasks, poke.route, HAIKU)
        self.chats = self._all("chats", chats, poke.play, HAIKU)

    def _all(self, step: str, tasks: list[dict], work, model: str, tries: int = 1) -> dict[str, dict]:
        """For steps where a missing answer would spoil the test."""
        for _ in range(tries):
            rows = self.paid(self.folder / f"{step}.jsonl", tasks, work, model)
            if len(rows) == len(tasks):
                break
        else:
            raise SystemExit(
                f"{len(tasks) - len(rows)} of the {step} failed. Run the same command again to retry them."
            )
        return rows

    def check(self, number: int, new: dict[str, list[dict]], *, extra_instructions: str = "") -> None:
        """Two checkers from different companies say where each question belongs. They never see the plan."""
        tasks: dict[str, list[dict]] = {SONNET: [], OTHER: []}
        questions = {}
        for who, asks in new.items():
            p = self.plans[who]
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
            system = CHECK.format(today=self.today(who), history=history, ending=ending) + extra_instructions
            items = []
            for q in asks:
                if q["id"] in self.text[who]:
                    items.append({"id": q["id"], "text": self.text[who][q["id"]]["text"]})
            random.Random(f"check {who}").shuffle(items)
            # Numbered again after shuffling, because the plan's own numbers give the answer away. Short, because a
            # model that miscopies one character of a long code spoils the whole batch.
            for n, item in enumerate(items, 1):
                questions[who, f"q{n}"], item["id"] = item["id"], f"q{n}"
            for n in range(0, len(items), 10):
                for model in tasks:
                    given = {"model": model, "system": system, "items": items[n : n + 10], "shape": "check"}
                    tasks[model].append(_task(f"{who}/{n // 10}", given, group=who))
        for file, model in ((f"check-sonnet-{number}", SONNET), (f"check-other-{number}", OTHER)):
            rows = self._all(file, tasks[model], _write, model, ROUNDS)
            for task in tasks[model]:
                answers = rows[task["key"]]["items"]
                _check_batch(task["input"]["items"], answers)  # also check resumed batches
                for item in answers:
                    self.checked[questions[task["key"].split("/")[0], item["id"]]][model] = item

    def measure(self) -> None:
        """How much filler makes each page as long as the person's full list."""
        tasks = []
        for who, p in self.plans.items():
            person = self._select(who, p)
            if len(person["workers"]) != LONGEST or any(person["selection"]["missing"].values()):
                continue  # not finished, so there is nothing to measure
            for filler in padding.FILLERS:
                given = {
                    "names": person["workers"],
                    "pages": panels.pages(person),
                    "filler": filler,
                    "model": HAIKU,
                }
                looks = padding.pad(person["workers"], [], filler, 1.0)
                tasks.append(
                    {"key": f"{who}/{filler}", "input": given, "print": fingerprint(given, looks, padding.CLOSE)}
                )
        for key, row in self.paid(self.folder / "filler.jsonl", tasks, padding.measure, HAIKU).items():
            who, filler = key.split("/")
            self.filler[who][filler] = {k: row[k] for k in ("list_tokens", "pages")}

    def _history(self, who: str, topics: list[dict]) -> tuple[dict, dict, dict, set]:
        """Associate workers with every earlier handoff, including the ones after a worker's report. Also returns the
        topics where Poke gave no name."""
        workers, blank = {t["id"]: [] for t in topics}, set()
        dates = {t["id"]: t["at"] for t in topics}
        requests = defaultdict(list)

        def record(topic, names, row):
            instructions = row.get("instructions") or []
            for i, name in enumerate(names):
                if not name.strip():
                    blank.add(topic)  # so nothing can be asked about it
                    continue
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
        return workers, made, requests, blank

    def _select(self, who: str, p: dict) -> dict:
        workers, made, requests, blank = self._history(who, p["topics"])
        kept, missing = [], Counter({"return": NEED["return"], "follow-up": NEED["follow-up"]})
        missing.update({"new/contact": NEED["new"] // 2, "new/thing": NEED["new"] // 2})
        by_kind, by_hint = defaultdict(Counter), defaultdict(Counter)
        chat = {"conversation": self.chats[who]["conversation"], "requests": requests}

        def gone(q):
            """A follow-up on a task that is already partly in the summary. The memory experiment can't use those."""
            names = workers.get(q["topic"], [])
            return q["kind"] == "follow-up" and (len(names) != 1 or memory.without(chat, names[0]) is None)

        for q in sorted(self.asked[who], key=gone):  # so they only fill up what is still missing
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
            elif topic and (len(names) != 1 or made[names[0]] != [topic] or topic in blank):
                q["result"] = "no single worker"
            elif not missing[_group(q)]:
                q["result"] = "spare"
            else:
                q["result"] = "kept"
                missing[_group(q)] -= 1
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
                        "similar": similar,
                    }
                )
            by_kind[kind][q["result"]] += 1
            by_hint[f"{kind}/{hint}"][q["result"]] += 1

        # Anyone with more than 1,000 workers loses some, but never those a question could be mixed up with.
        must = {n for q in kept for n in [*q["right"], *q["similar"][:5]]}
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
            "missing": missing,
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
            "history_version": HISTORY_VERSION,
            "about": people()[who]["about"],
            "today": self.today(who),
            "workers": roster,
            "questions": kept,
            "conversation": self.chats[who]["conversation"],
            "requests": {n: sorted(requests[n], key=lambda pair: pair[0]) for n in roster},
            "filler": self.filler[who],
            "selection": selection,
        }

    def tasks(self, who: str) -> list[dict]:
        """Every task with its texts and workers, and how many of its messages were handed over in the recent chat. The
        short D starts from this, so that nobody needs the build folder."""
        rows, topics = [], self.plans[who]["topics"]
        workers, _, _, blank = self._history(who, topics)
        for topic in topics:
            ident = topic["id"]
            written = self.text[who].get(ident, {})  # a task without a text was never sent, and has no worker
            texts = {k: written[k] for k in ("text", "report", "reply", "second_report") if k in written}
            row = dict(id=ident, **texts, workers=workers[ident] + [""] * (ident in blank))
            if "beat" in topic and written:
                row["reports"] = sum(
                    turn["topic"] == ident
                    and turn["text"] in (written["text"], written["reply"])
                    and any(name.strip() for name in turn["names"])
                    for turn in self.chats[who]["gave"]
                )
            rows.append(row)
        return rows

    def freeze(self) -> None:
        """Save every finished person, even if somebody else is still short, and say who is."""
        self.folder.mkdir(parents=True, exist_ok=True)
        self.ready.mkdir(parents=True, exist_ok=True)
        (self.ready.parent / "history").mkdir(exist_ok=True)
        short = []
        for who, p in self.plans.items():
            data = self._select(who, p)
            counts = data["selection"]
            audit = {
                **counts,
                "questions": [
                    {key: q[key] for key in ("id", "set", "kind", "hint", "topic", "result")}
                    | {"checks": self.checked.get(q["id"], {})}
                    for q in self.asked[who]
                ],
            }
            (self.folder / f"selection-{who}.json").write_text(json.dumps(audit, indent=1) + "\n", encoding="utf-8")
            print(
                f"  {who}: {len(data['questions'])} questions kept, {counts['workers']} workers, "
                f"{counts['shared_workers']} with more than one topic"
            )
            left = [f"{n} {kind}" for kind, n in counts["missing"].items() if n]
            if len(data["workers"]) < LONGEST:
                left = [f"{LONGEST - len(data['workers'])} workers"]
            elif not left and set(data["filler"]) != set(padding.FILLERS):
                left.append("the length of the filler")
            if left:
                short.append(f"{who} ({', '.join(left)})")
                continue
            (self.ready / f"{who}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
            )
            (self.ready.parent / "history" / f"{who}.jsonl").write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in self.tasks(who)), encoding="utf-8"
            )
        self.review()
        if short:
            raise SystemExit(
                f"{len(self.plans) - len(short)} of {len(self.plans)} people are finished and saved. Still short: "
                f"{'; '.join(short)}. See selection-*.json. To go on without them, name the others after --people."
            )

    def review(self) -> None:
        """A sheet for a person to check: every disagreement, and 50 questions where everyone agreed."""
        rows, rng = [], random.Random("review")
        asks = [(who, q) for who, asked in self.asked.items() for q in asked if q["id"] in self.text[who]]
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
    for who in ids:  # an older version of a person must not be used if this stops halfway
        (ready / f"{who}.json").unlink(missing_ok=True)
        (ready.parent / "history" / f"{who}.jsonl").unlink(missing_ok=True)
    builder = Builder(ids, paid, folder, ready)
    for step in (builder.write, builder.name, builder.ask, builder.measure, builder.freeze):
        step()
    print("Simple rules that need no model, on the longest list:")
    for rule, right in curve.tricks({i: p for i, p in curve.load(ready).items() if i in ids}).items():
        print(f"  {rule}: {right:.0%} right")
