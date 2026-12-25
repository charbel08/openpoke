from collections import Counter

import pytest

from evals.overload import plan


@pytest.fixture(scope="module", params=["development"])
def plans(request):
    return {who: plan.plan(who) for who in plan.group(request.param)}


def test_groups_do_not_overlap():
    test, development = plan.group("test"), plan.group("development")
    assert (len(test), len(development)) == (20, 5) and not set(test) & set(development)


def test_the_same_plan_every_time(plans):
    assert all(plan.plan(who) == made for who, made in plans.items())


def test_every_topic_is_a_different_job_and_in_order(plans):
    for made in plans.values():
        topics = made["topics"]
        assert len({t["job"] for t in topics}) == len(topics) == plan.TOPICS
        assert [t["at"] for t in topics] == sorted({t["at"] for t in topics})
        assert topics[-1]["beat"] == "waiting" and topics[-1]["contact"]


def test_questions(plans):
    for made in plans.values():
        topics = {t["id"]: t for t in made["topics"]}
        jobs_of = Counter(t["contact"] for t in made["topics"])
        assert Counter(q["kind"] for q in made["asks"]) == plan.WRITE
        assert len({q["id"] for q in made["asks"]}) == len(made["asks"])
        old = [q for q in made["asks"] if q["kind"] == "return"]
        assert len({q["topic"] for q in old}) == len(old)
        assert not any("beat" in topics[q["topic"]] for q in old)  # not in the conversation Poke sees
        ages = sorted(int(q["topic"][1:]) for q in old)
        assert ages[0] < 100 and ages[-1] > 1100  # from the oldest to the newest
        for q in made["asks"]:
            if q["kind"] == "new":  # nobody it could belong to
                assert q["about"]["job"] not in {t["job"] for t in topics.values()}
                assert q["about"]["contact"] is None or q["about"]["contact"] not in jobs_of
            elif q["hint"] == "contact":
                assert jobs_of[topics[q["topic"]]["contact"]] == 1  # the name alone settles it
            assert q["topic"] not in q["lookalikes"]


def test_half_of_the_new_questions_name_nobody(plans):
    """Otherwise 'a name I have not seen means a new worker' would solve the test."""
    for made in plans.values():
        named = [q["about"]["contact"] is not None for q in made["asks"] if q["kind"] == "new"]
        assert sum(named) == len(named) / 2
