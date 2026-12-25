"""The generated benchmark needs no external checkout. Opt in with OPENPOKE_PR1 for the pinned data."""

import hashlib
import io
import json
import os
import tarfile
from pathlib import Path

import pytest

from evals.overload import history
from evals.overload.generator import Worker


@pytest.fixture
def miniature(tmp_path, monkeypatch):
    # Required, direct and new visits plus a follow-up. The target is last in creation order.
    names = [f"Worker {i}" for i in range(50)] + ["A & B"]
    opener = dict(id="v1", topic="a", message="Did it arrive?", right=["A & B"], at="2027-01-03")
    direct = dict(opener, id="v2", at="2027-01-06")
    new = dict(opener, id="v3", right=[], at="2027-01-07")
    follow = dict(opener, id="f1", message="Send <it>", anchor="v1", source="v2", at="2027-01-05")
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:xz") as tar:
        def add(filename, text):
            data = text.encode()
            member = tarfile.TarInfo(filename)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))

        add("conversations/v1.txt", "Earlier")
        add("conversations/v3.txt", "Another visit")
        add("conversations/v2.txt", 'Earlier\n[SUCCESS] A &amp; B: ready\n'
                                    '<user_message timestamp="2027-01-05">Send &lt;it&gt;</user_message>\nlater')
        for i in range(50):
            add(f"workers/worker-{i}.log", '<agent_request timestamp="2027-01-01">Hello</agent_request>')
        add("workers/a-b.log", '<agent_request timestamp="2027-01-02">A &amp; B\\ncheck</agent_request>\n'
                               '<tool_response timestamp="2027-01-02">ignore</tool_response>\n'
                               '<agent_request timestamp="2027-01-04">Later</agent_request>\n'
                               '<agent_request timestamp="2027-01-05">Current</agent_request>')
        add("workers/future.log", '<agent_request timestamp="2027-01-09">Future</agent_request>')

    inputs = {
        "data/workers.json": json.dumps([{"name": n} for n in names + ["Future"]]).encode(),
        "data/saved_chat.tar.xz": archive.getvalue(),
        "data/messages.json": json.dumps([opener, direct, new]).encode(),
        "data/followups.json": json.dumps([follow]).encode(),
        "data/annotations.json": b'{"direct": {"v2": {}}}',
    }
    for method in ("stress", *history.METHODS):
        rows = []
        for mid in (["v1", "v2", "v3"] if method == "stress" else ["v1", "v2", "v3", "f1"]):
            labels = history.STRESS if method == "stress" else ["followups" if mid == "f1" else "chronological"]
            for label in labels:
                shown = {"stress10": names[-10:], "stress50": names[-50:], "mix": names[-10:],
                         "bm25": names[:10]}.get(label if method == "stress" else method, names)
                for n in (history.TRIES if mid != "v3" else (1,)):
                    given = names[-1:] if label != "stressall" or n == 1 else names[-2:]
                    rows.append(json.dumps({"message": mid, "listed": label, "try": n, "shown": shown,
                                            "method": "server" if method in ("stress", "full") else method,
                                            "gave_to": given}))
        inputs[f"results/{method}.jsonl"] = "\n".join(rows).encode()

    assert inputs.keys() == history._SHA256.keys()
    for name, content in inputs.items():
        path = tmp_path / "evals" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        monkeypatch.setitem(history._SHA256, name, hashlib.sha256(content).hexdigest())
    return tmp_path


def test_reconstructs_only_pre_turn_requests_and_transcript(miniature):
    stress, followups = history.load(miniature)
    early, = stress
    late, = followups
    assert early.id == "v1" and late.id == "f1"  # v2 permits a direct reply
    assert len(early.requests) == 51 and "Future" not in late.requests
    assert early.requests["A & B"] == [("2027-01-02", "A & B\ncheck")]
    assert late.requests["A & B"] == early.requests["A & B"] + [("2027-01-04", "Later")]
    assert late.conversation == "Earlier\n[SUCCESS] A &amp; B: ready"
    assert set(early.shown) == {(label, n) for label in history.STRESS for n in history.TRIES}
    small, _, full = history.routing(stress)
    assert small["score"] == 1 and full["drop"] == 2 / 3 and full["low"] is None
    assert not early.correct["stressall", 2]  # owner plus an extra worker
    _, bm25, _ = history.followup_stats(followups)
    assert bm25["hidden"] == bm25["right_hidden"] == bm25["hidden_named"] == 3


def test_rejects_unpinned_input(miniature):
    (miniature / "evals/results/mix.jsonl").write_text("")
    with pytest.raises(ValueError, match="mix.jsonl"):
        history.load(miniature)


def test_hybrid_preserves_positions_recency_and_the_exact_saved_ten(miniature):
    turn = history.load(miniature)[0][0]
    turn.requests["Worker 0"].append(("2027-01-02", "A second request"))
    original = list(turn.requests)
    # Include collisions with earlier, future, retained and already sampled names.
    names = ["Worker 0", "Future", "A & B", "Fresh 0"] + [f"Fresh {i}" for i in range(41)]
    pool = (Worker(name, "2099-01-01", f"Contact {name}") for name in names)
    replacement = history.neutral_roster(turn, 1, pool)
    retained = turn.shown["stress10", 1]
    assert list(replacement) == [f"Fresh {i}" for i in range(41)] + retained
    assert list(turn.requests) == original
    for old, new in zip(original, replacement):
        if old in retained:
            assert old == new and replacement[new] == turn.requests[old]
        else:
            last = max(ts for ts, _ in turn.requests[old])
            assert replacement[new] == [(last, f"Contact {new}")]
    with pytest.raises(ValueError, match="Not enough distinct neutral workers"):
        history.neutral_roster(turn, 1, [])


@pytest.mark.parametrize("problem", ["future", "duplicate name", "duplicate trial", "missing trial"])
def test_rejects_unmatched_or_impossible_trials(miniature, monkeypatch, problem):
    name = "results/stress.jsonl"
    path = miniature / "evals" / name
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    if problem == "future":
        rows[0]["shown"][0] = "Future"
    elif problem == "duplicate name":
        rows[0]["shown"][0] = rows[0]["shown"][1]
    elif problem == "duplicate trial":
        rows.append(rows[0])
    else:
        rows.pop()
    path.write_text("\n".join(map(json.dumps, rows)))
    monkeypatch.setitem(history._SHA256, name, hashlib.sha256(path.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="Invalid roster|duplicate|Missing"):
        history.load(miniature)


@pytest.mark.skipif(not os.getenv("OPENPOKE_PR1"), reason="set OPENPOKE_PR1 to the pinned PR #1 checkout")
def test_reproduces_saved_routing_and_hidden_handoffs():
    stress, followups = history.load(Path(os.environ["OPENPOKE_PR1"]))
    points = history.routing(stress)
    assert [p["right"] for p in points] == [263, 241, 236]
    assert [p["duplicates"] for p in points] == [14, 25, 33]
    assert all((p["cases"], p["topics"], p["trials"]) == (94, 66, 282) for p in points)
    assert [round(100 * points[-1][k], 1) for k in ("drop", "low", "high")] == [9.6, 5.0, 14.5]
    single = history.routing([t for t in stress if len(t.right) == 1])
    assert [(p["cases"], p["right"]) for p in single] == [(79, 219), (79, 199), (79, 199)]
    assert [round(100 * single[-1][k], 1) for k in ("drop", "low", "high")] == [8.4, 3.2, 14.2]
    stats = history.followup_stats(followups)
    assert [(p["shown"], p["right"], p["right_hidden"]) for p in stats] == [(54, 51, 0), (27, 47, 20), (54, 51, 0)]
    assert stats[1]["hidden_named"] == 27
