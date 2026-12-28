"""Small helpers that several eval tests use."""

from evals.overload import curve, fix, models

MOMENT = "2027-09-21T13:18"


def tasks_for(data, arms, tries=1):
    """The questions a run would ask. Each worker's card repeats its request."""
    cards = {
        who: [(at, name, "card", f"1\nMatter: {text}") for at, name, kind, text in fix.saved(p) if kind == "request"]
        for who, p in data.items()
    }
    return {t["key"]: t for t in curve.tasks(data, arms, tries, models.HAIKU, cards=cards)}


def hand(name, text="do it"):
    return "send_message_to_agent", {"agent_name": name, "instructions": text}


def say(text):
    return "send_message_to_user", {"message": text}
