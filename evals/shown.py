"""Inspect the roster in the actual interaction prompt, without calling the model."""

from __future__ import annotations

import argparse
import re
from collections import Counter
from contextlib import contextmanager
from html import unescape
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from unittest.mock import patch

from evals.baselines import METHODS, shortlist
from evals.cases import LEGACY, SIZES, TRIES, Message, SavedChat, Size
from server.agents.interaction_agent import agent
from server.services.execution import get_agent_roster


def add_options(parser: argparse.ArgumentParser):
    parser.add_argument("--method", choices=("server", *METHODS), default="server",
                        help="use the server as-is (default), or show an eval-only ranked list")
    parser.add_argument("--top-k", type=int, default=10, help="number of names for a ranked list")


@contextmanager
def display(chat: SavedChat, message: Message, size: Size, attempt: int, method: str, k: int):
    """Only the renderer sees a shortlist. Tools still create/reuse against the entire roster."""
    if method == "server" and size not in ("stress10", "stress50"):
        yield
        return
    if k < 1:
        raise ValueError("--top-k must be positive")
    names = chat.candidates(message, size, attempt)
    if method != "server":
        requests = chat.requests_for(message, size, attempt)
        names = shortlist(method, message.text, {w: requests[w] for w in names},
                          k, seed=f"{message.id}/{attempt}")
    render = agent._render_active_agents

    def ranked():
        with patch.object(get_agent_roster(), "get_agents", return_value=names):
            return render()

    with patch.object(agent, "_render_active_agents", ranked):
        yield


def workers_shown(roster: str) -> list[str]:
    return [unescape(name) for name in re.findall(r'<agent name="([^"]*)"', roster)]


def roster_stats(page: str) -> dict:
    """Count only the roster, even if another part of the prompt mentions agent names."""
    body = page.split("</conversation_history>", 1)[1]
    roster = body.split("<active_agents>", 1)[1].split("</active_agents>", 1)[0]
    return {"shown": workers_shown(roster), "roster_chars": len(roster.strip()),
            "roster_lexical_tokens": len(re.findall(r"\w+|[^\w\s]", roster))}


def report(chat: SavedChat, sizes=LEGACY, method="server", k=10) -> str:
    lines = ["All returning messages, including those allowing direct replies.",
             f"{'Replay':<17}{'Right one shown':<22}{'Names':>8}{'Chars':>9}{'Lexical tokens':>17}"]
    missed = Counter()
    for size in sizes:
        hits, names, chars, tokens = 0, [], [], []
        # Repeated passes only when sampling distractors or resolving ranking ties.
        tries = TRIES if size in (10, 50, "stress10", "stress50") or method != "server" else TRIES[:1]
        for message in chat.messages_for(size):
            if not message.right:
                continue
            for attempt in tries:
                chat.set_up(message, size, attempt)
                with display(chat, message, size, attempt, method, k):
                    stats = roster_stats(chat.page(message))
                names.append(len(stats["shown"]))
                chars.append(stats["roster_chars"])
                tokens.append(stats["roster_lexical_tokens"])
                if set(message.right) & set(stats["shown"]):
                    hits += 1
                else:
                    missed[message.id, size, message.text] += 1
        if names:
            found = f"{hits} of {len(names)} ({hits / len(names):.0%})"
            lines.append(f"{size!s:<17}{found:<22}{mean(names):>8.1f}{mean(chars):>9.0f}{mean(tokens):>17.0f}")
    for (mid, size, text), n in missed.items():
        condition = f"{size} workers" if isinstance(size, int) else size
        lines.append(f"Not shown: {mid}, {condition}, {n}x: {text}")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", choices=list(map(str, SIZES)), default=["chronological", "followups"])
    add_options(parser)
    args = parser.parse_args()
    if args.top_k < 1:
        parser.error("--top-k must be positive")
    with TemporaryDirectory() as folder:
        print(report(SavedChat(Path(folder)), [s for s in SIZES if str(s) in args.sizes], args.method, args.top_k))
