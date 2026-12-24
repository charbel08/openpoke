"""Check the policy against pre-turn facts, and follow-up provenance against the saved chat."""

import json
import re
from collections import Counter
from datetime import datetime, timedelta
from html import escape

import pytest

from evals.cases import DATA, _saved_files
from evals.labels import DIRECT, REUSE, load_followups
from server.services.execution.log_store import _slugify


def fixture(name):
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def worker_log(name):
    return _saved_files()[f"workers/{_slugify(name)}.log"]


def test_policy_exceptions_have_evidence_before_the_turn():
    messages = {m["id"]: m for m in fixture("messages")}
    policy = fixture("annotations")
    assert DIRECT == policy["direct"].keys()
    assert REUSE.keys() == policy["reuse"].keys()
    for key in DIRECT:
        assert policy["direct"][key]["evidence"] in _saved_files()[f"conversations/{key}.txt"]
        assert messages[key]["right"]
    for key, workers in REUSE.items():
        assert not messages[key]["right"]
        for name in workers:
            earlier = [line for line in worker_log(name).splitlines()
                       if re.search(r'timestamp="([^"]+)"', line)[1] < messages[key]["at"]]
            assert policy["reuse"][key]["evidence"] in "\n".join(earlier)


def test_followup_history_ends_at_the_exact_user_turn_and_preserves_the_earlier_summary():
    messages = {m["id"]: m for m in fixture("messages")}
    rows = fixture("followups")
    assert Counter(r["kind"] for r in rows) == {"approval": 6, "correction": 6, "context": 6}
    assert len({r["id"] for r in rows}) == len(rows)
    files = _saved_files()
    for row, turn in zip(rows, load_followups(files), strict=True):
        assert messages[row["anchor"]]["at"] < turn["at"] < messages[row["source"]]["at"]
        history = turn["conversation"]
        assert max(re.findall(r'timestamp="([^"]+)"', history)) < turn["at"]
        marker = f'<user_message timestamp="{turn["at"]}">{escape(turn["message"], quote=False)}</user_message>'
        assert files[f"conversations/{row['source']}.txt"].startswith(history + "\n" + marker)
        assert history.startswith(files[f"conversations/{row['anchor']}.txt"] + "\n")


def test_followups_reuse_a_worker_that_participated_and_received_the_followup():
    requests = [(stamp, worker["name"]) for worker in fixture("workers")
                for stamp in re.findall(r'<agent_request timestamp="([^"]+)"', worker_log(worker["name"]))]
    for turn in load_followups(_saved_files()):
        owner, = turn["right"]
        assert f"[SUCCESS] {owner}:" in turn["conversation"]
        # The single handoff in the next few seconds corroborates the label.
        until = str(datetime.fromisoformat(turn["at"]) + timedelta(seconds=7))
        assert [name for stamp, name in requests if turn["at"] < stamp <= until] == [owner]


def test_followup_rejects_a_summary_rewritten_after_the_fact():
    files = _saved_files().copy()
    source = f"conversations/{fixture('followups')[0]['source']}.txt"
    files[source] = files[source].replace("<conversation_summary>", "<conversation_summary>Leaked answer", 1)
    with pytest.raises(ValueError, match="pre-turn"):
        load_followups(files)
