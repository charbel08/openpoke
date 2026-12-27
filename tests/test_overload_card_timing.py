"""A report can cause Poke to send the same worker another request in the same minute."""

import pytest

from evals.overload import __main__ as cli, cards, fix, models


def test_report_finishes_the_earlier_job_before_the_next_request():
    first, shared, last = "2027-01-01T09:00", "2027-01-01T09:02", "2027-01-01T09:04"
    person = {
        "requests": {"Shop": [[first, "Send the letter"], [shared, "Find the invoice"]]},
        "conversation": (
            '<agent_message timestamp="2027-01-01 09:02:00">[SUCCESS] Shop: Sent</agent_message>\n'
            '<agent_message timestamp="2027-01-01 09:04:00">[SUCCESS] Shop: Found</agent_message>'
        ),
    }
    # The shared log order is part of the original shortlist trial fingerprints.
    assert [kind for at, _, kind, _ in fix.saved(person) if at == shared] == ["request", "result"]
    (task,) = cards.tasks({"p": person}, models.HAIKU)
    assert task["input"]["work"] == [
        [[first, "Shop", "request", "Send the letter"], [shared, "Shop", "result", "Sent"]],
        [[shared, "Shop", "request", "Find the invoice"], [last, "Shop", "result", "Found"]],
    ]


@pytest.mark.parametrize(
    "who, worker, job_lengths",
    [
        ("helen", "Maddox Thorne Whitlock Complaint", [2, 1, 2, 1]),
        ("viktor", "Garrick Locksmiths Rehearsal Room Lock", [1, 2, 1]),
    ],
)
def test_saved_reports_belong_to_the_request_before_they_arrived(who, worker, job_lengths):
    tasks = cards.tasks(cli.cohort(cli.HERE, [who]), models.HAIKU)
    work = next(t["input"]["work"] for t in tasks if t["input"]["name"] == worker)
    assert [len(job) for job in work] == job_lengths
    assert all(job[0][0] < job[1][0] for job in work if len(job) == 2)
