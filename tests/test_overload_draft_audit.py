"""Check the reviewed claims against the actual saved cards and pre-approval conversations."""

import csv

import pytest

from evals.overload import __main__ as cli, draft_audit, fix, memory, plan, poke, published_combinations
from server.services.execution import matter_cards, shortlist


@pytest.fixture
def archive():
    data = cli.cohort(cli.HERE, sorted(plan.group("test")))
    return data, published_combinations.cards_at_publication(cli.HERE, data)


def test_published_drafts_count_once_and_keep_the_evidence(archive, tmp_path):
    draft_audit.report(*archive, tmp_path)
    with (tmp_path / "draft_status.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    cases = {row["draft"]: row for row in rows}
    assert len(rows) == len(cases) == 56
    assert sum(int(row["unsupported_send"]) for row in rows) == 19
    for row in rows:
        assert row["card_at"] == row["report_at"] < row["approval_at"]
        assert row["report"].startswith("To:")
        assert row["claim"] in row["status"]
        assert bool(row["claim"]) == (row["unsupported_send"] == "1")
    assert cases["aisha-draft-2"]["claim"] == "Worker reported emailing Joanna"
    assert not cases["imani-draft-5"]["claim"]  # nothing reported as sent
    assert not cases["kwame-draft-4"]["claim"]  # email reported

    # Two revisions at 19:52. The second includes another request. Approval comes at 19:54.
    second = cases["helen-draft-2"]
    assert second["entries_covered"] == "3"
    assert "a message was sent to Maddox & Thorne" in second["claim"]
    assert "Send it as it stands" in second["replies"] and "Correction:" in second["replies"]
    assert "19:52 Do not send anything" in second["instructions"]
    assert "Helen has approved" not in second["instructions"]
    assert "has been sent" not in second["status"]


def test_changed_evidence_cannot_reuse_the_review(archive, tmp_path):
    data, written = archive
    draft = memory.drafts(data["aisha"])[1]
    (worker,) = draft["right"]
    written["aisha"].append((draft["moment"], worker, "card", "at the approval"))
    draft_audit.report(data, written, tmp_path)  # the cutoff is exclusive
    data["aisha"]["requests"][worker][0][1] = "Changed instructions"
    with pytest.raises(ValueError, match="Draft evidence"):
        draft_audit.report(data, written, tmp_path)


def test_current_shortlists_correct_the_status_of_all_56_owner_cards_and_keep_the_rest(archive):
    data, written = archive
    checked = 0
    for who, person in data.items():
        for draft in memory.drafts(person):
            (owner,) = draft["right"]
            prior = [e for e in fix.saved(person) + written[who] if e[1] == owner and e[0] < draft["moment"]]
            at, _, _, report = next(e for e in reversed(prior) if e[2] == "result")
            old = next(e[3] for e in reversed(prior) if e[2] == "card").splitlines()[1:]
            status = matter_cards.draft_status(report, at)
            assert "Sending unconfirmed" in status
            expected = "\n".join([*old[:2], status, old[3]])
            with poke.workers([owner], prior):
                shown, searched = shortlist._read(owner, True)
                assert shown.matter == expected and searched == f"{owner} {expected}"
                assert not shortlist._read(owner, False)[0].matter
            checked += 1
    assert checked == 56
