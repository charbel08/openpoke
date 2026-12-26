"""A free stand-in for the models, to try every step before paying.

It writes plain sentences with a number in them, and as Poke it finds the worker with that number. It gets some wrong on
purpose, more with longer lists, so the test has a known answer to find. It also counts tokens the way Anthropic bills
them, which gives the price of a real run.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
from html import unescape
from pathlib import Path

# Measured on 990 earlier calls of the same Poke with Haiku 5.5.
CHARACTERS_PER_TOKEN, POKE_ANSWER = 2.3, 690
CARD_ANSWER = 370  # on 2,159 matter cards, also by Haiku 5.5
PLAIN = 1.3  # tokens for each word of a line that is only words. A guess, but plain words do take fewer than names
THINKING = 3_000  # a guess for our own requests, to be replaced by what the pilot shows
WRONG = {10: 0.04, 30: 0.08, 100: 0.14, 300: 0.20, 1000: 0.30}  # the planted error at each length


def _chance(*parts) -> random.Random:
    return random.Random(hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest())


def _code(request: str) -> str:
    """Stands for a real request, which has no number of its own. Six digits, where the stand-in's numbers have four."""
    return str(100_000 + _chance(request).randrange(900_000))


def _tokens(value) -> int:
    text, plain = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), []
    rest = re.sub(r"^[A-Za-z .]+$", lambda line: plain.append(line[0]) or "", text, flags=re.MULTILINE)
    return int(len(rest) / CHARACTERS_PER_TOKEN + PLAIN * sum(len(line.split()) for line in plain)) + 1


def _usage(body: dict, output: int) -> dict:
    """What Anthropic would bill. Stored text is remembered as empty files, so that every process sees it."""
    store = Path(os.environ["OVERLOAD_REHEARSAL_CACHE"])
    blocks = [
        {"text": json.dumps(body.get("tools", []))},
        *body.get("system", []),
        *(b for m in body["messages"] for b in m["content"]),
    ]
    seen, total, reused, written = hashlib.sha256(body["model"].encode()), 0, 0, 0
    for block in blocks:
        content = (
            block["text"] if "text" in block else json.dumps({k: v for k, v in block.items() if k != "cache_control"})
        )
        seen.update(content.encode())
        total += _tokens(content)
        place = store / seen.hexdigest()
        if place.exists():
            reused = total
        elif "cache_control" in block and total >= 1024:
            place.touch()
            written = total
    return {
        "input_tokens": total - max(reused, written),
        "cache_read_input_tokens": reused,
        "cache_creation_input_tokens": max(0, written - reused),
        "output_tokens": output,
    }


def answer(body: dict) -> dict:
    if "max_tokens" not in body:  # only counting
        return {"input_tokens": _tokens(body["messages"][0]["content"])}
    if "output_config" in body and "retention" in body["output_config"]["format"]["schema"]["properties"]:
        text = json.dumps(_review(body))
        content, output = [{"type": "text", "text": text}], _tokens(text) + THINKING
    elif "output_config" in body:
        items = [json.loads(line) for line in body["messages"][0]["content"][0]["text"].splitlines()]
        fields = body["output_config"]["format"]["schema"]["properties"]["items"]["items"]["properties"]
        write = (
            _check if "answer" in fields else _live if "report" in fields else _later if "hint" in items[0] else _first
        )
        text = json.dumps({"items": [write(item, body) for item in items]})
        content, output = [{"type": "text", "text": text}], _tokens(text) + THINKING
    elif body.get("tools"):
        content, output = _poke(body), POKE_ANSWER
    elif body.get("system", [{"text": ""}])[0]["text"].startswith("You keep the index card"):
        content, output = [{"type": "text", "text": _card(body)}], CARD_ANSWER
    else:
        content = [
            {"type": "text", "text": "Summary of what happened so far. " + "The user asked for something. " * 200}
        ]
        output = _tokens(content[0]["text"])
    stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
    return {"content": content, "stop_reason": stop, "usage": _usage(body, output)}


# -- As the writer --


def _first(item: dict, body: dict) -> dict:
    slip = _chance(item, body).random() < 0.03  # now and then it forgets the name, which the checks must catch
    named = f" with {item['contact']}" if item["contact"] and not slip else ""
    return {"id": item["id"], "text": f"can you {item['job']}{named}, number {item['id'][1:]}"}


def _live(item: dict, body: dict) -> dict:
    number, two = item["id"][1:], item["kind"] in ("draft", "question")
    more = "They were friendly, gave a price, and said that somebody would call back before the end of the week. "
    report = {
        "done": f"That is done for number {number}. {more}",
        "question": f"Monday or Tuesday for {number}? {more}",
    }.get(item["kind"], f"To: {item['contact']}\nSubject: number {number}\n\nHello, {4 * more}Thank you.")
    if report.startswith("To:") and _chance("no email", item, body).random() < 0.1:  # the checks must catch this too
        report = f"Drafted the email about number {number}."
    return {
        **_first(item, body),
        "report": report,
        "reply": f"yes, go ahead with number {number}" if two else "",
        "second_report": f"Sent for number {number}." if two else "",
    }


def _later(item: dict, body: dict) -> dict:
    number = re.search(r"number (\d+)", item.get("earlier", "")) or ["", _code(item.get("earlier", ""))]
    if "A few words" in item["hint"]:
        text = f"that looks good, {item['now']}"
    elif "earlier" in item:
        named = f" with {item['contact']}" if item["hint"].startswith("Name the") else ""
        text = f"about number {number[1]}{named}, any news"
    else:
        text = f"please {item['job']}" + (f" with {item['contact']}" if item["contact"] else ", find me someone")
    return {"id": item["id"], "text": text}


def _check(item: dict, body: dict) -> dict:
    page = body["system"][0]["text"]
    number = re.search(r"number (\d+)", item["text"])
    if _chance(item, body["model"]).random() < 0.04:
        return {"id": item["id"], "answer": "unclear", "earlier": ""}
    if "looks good" in item["text"]:
        return {"id": item["id"], "answer": "same", "earlier": re.findall(r"^(t\d+) \|", page, re.MULTILINE)[-1]}
    if number and len(number[1]) == 6:
        rows = re.findall(r"^(t\d+) \| \S+ \| (.*)$", page, re.MULTILINE)
        return {"id": item["id"], "answer": "same", "earlier": next(t for t, text in rows if _code(text) == number[1])}
    return {"id": item["id"], "answer": "same" if number else "new", "earlier": f"t{number[1]}" if number else ""}


def _card(body: dict) -> str:
    """The name, and the first request or whatever the last card said about it."""
    page = body["messages"][0]["content"][0]["text"]
    name = re.search(r"^Worker: (.+)$", page, re.MULTILINE)
    matter = re.search(r"^(?:Matter:|\[.*\] Asked to:) (.+)$", page, re.MULTILINE)
    return f"Matter: {matter[1][:300]}\nPeople: {name[1][:100]}\nStatus: Asked for it\nAlso: errand, job, thing"


def _review(body: dict) -> dict:
    """Marks every place that shares the number, if there is one, and two thirds of the words of the worker's name."""
    page = json.loads(body["system"][0]["text"].splitlines()[-1])
    task = json.loads(body["messages"][0]["content"][0]["text"])

    def words(text):
        return set(re.findall(r"\w{3,}", unescape(unescape(text)).casefold()))

    name = words(task["owner"])
    marks = {
        key: [
            n
            for n, text in enumerate(page[key], 1)
            if name and 3 * len(name & words(text)) >= 2 * len(name) and {w for w in name if w.isdigit()} <= words(text)
        ]
        for key in ("summary", "tail")
    }
    found = unescape(unescape(" ".join(page["summary"][n - 1] for n in marks["summary"]))).casefold()
    label = "absent" if not found else "linked" if task["owner"].casefold() in found else "task"
    return {"id": task["id"], "retention": label, **marks}


# -- As Poke --


def _call(name: str, **values) -> dict:
    return {
        "type": "tool_use",
        "id": "toolu_" + _chance(name, values).randbytes(8).hex(),
        "name": name,
        "input": values,
    }


def _poke(body: dict) -> list[dict]:
    page = "".join(b["text"] for b in body["messages"][0]["content"])
    conversation, _, rest = page.partition("</conversation_history>")
    names, _, turn = rest.partition("</active_agents>")
    if "<new_agent_message>" in turn:
        if len(body["messages"]) == 1:
            return [_call("send_message_to_user", message=turn.split(">")[1].split("<")[0].strip())]
        # Only the next round reveals whether the report led to a second worker.
        if _chance(page).random() < 0.02:
            return [_call("send_message_to_agent", agent_name="Second opinions", instructions="Please check this")]
        return []
    names = [unescape(n) for n in re.findall(r'<agent name="([^"]*)"', names)]
    if len(body["messages"]) > 1:  # OpenPoke found similar workers, so choose among those
        results = [json.loads(b["content"]) for b in body["messages"][-1]["content"] if b["type"] == "tool_result"]
        cards = [r["result"].get("similar_agents", []) for r in results if r["tool"] == "send_message_to_agent"]
        names = [card["name"] for found in cards for card in found]
    text, chance = turn.split("<new_user_message>")[1].split("</new_user_message>")[0].strip(), _chance(page)
    number = re.search(r"number (\d+)", text)
    if number and len(number[1]) == 6:  # a real request, whose worker only the oracle's note tells
        notes = re.findall(
            r"^Earlier request: (.*)\nWorker: (.*?)(?:</conversation_summary>)?$", conversation, re.MULTILINE
        )
        told = {_code(unescape(unescape(request))): unescape(unescape(worker)) for request, worker in notes}
        own = told.get(number[1])
    elif number:
        own = next((n for n in names if n.endswith(number[1])), None)
    else:
        recent = [unescape(unescape(n)) for n in re.findall(r"\[SUCCESS\] (.*?):", conversation)]
        own = recent[-1] if "looks good" in text and recent else None
    planted = (
        next((p for size, p in WRONG.items() if len(names) <= size), 0.3)
        if len(names) >= 10 and conversation.count("\n") > 5
        else 0.0
    )
    if names and chance.random() < planted:
        own = chance.choice([n for n in names if n != own]) if chance.random() < 0.5 or not own else None
    words = [w.capitalize() for w in re.findall(r"[A-Za-z&']+", text.split(" with ")[-1])[:4]]
    if number and not names and int(number[1]) % 20 < 2:  # now and then two topics get the same worker
        own = f"Errands {int(number[1]) // 20}"
    given = own or " ".join([*words, number[1] if number else str(chance.randrange(10_000, 99_999))])
    return [
        _call("send_message_to_user", message="On it."),
        _call("send_message_to_agent", agent_name=given, instructions=f"Please handle this: {text}"),
    ]
