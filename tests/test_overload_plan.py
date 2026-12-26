from collections import Counter
from datetime import datetime, timedelta

import pytest

from evals.overload import plan


@pytest.fixture(scope="module", params=["development"])
def plans(request):
    return {who: plan.plan(who) for who in plan.group(request.param)}


def test_groups_do_not_overlap():
    groups = [plan.group(name) for name in ("test", "reserve", "development")]
    assert [len(ids) for ids in groups] == [10, 10, 5]
    assert sorted(sum(groups, [])) == sorted(plan.group("all")) and len(set(sum(groups, []))) == 25


def test_the_same_plan_every_time(plans):
    assert all(plan.plan(who) == made for who, made in plans.items())


def test_every_topic_is_a_different_job_and_in_order(plans):
    for made in plans.values():
        topics = made["topics"]
        assert len({t["job"] for t in topics}) == len(topics) == plan.TOPICS
        assert [t["at"] for t in topics] == sorted({t["at"] for t in topics})
        assert topics[-1]["beat"] == "waiting" and topics[-1]["contact"]
        # Poke promises a draft before it contacts anyone, so work for others is never simply done
        assert all((t["beat"] == "done") == (t["who"] == "nobody") for t in topics if "beat" in t)


def test_the_chat_never_goes_back_in_time():
    """The second report comes six minutes after a topic starts."""
    for who in plan.people():
        starts = [datetime.fromisoformat(t["at"]) for t in plan.plan(who)["topics"] if "beat" in t]
        assert len(starts) == plan.LIVE
        assert min(b - a for a, b in zip(starts, starts[1:])) >= timedelta(minutes=plan.APART) > timedelta(minutes=6)


def test_questions(plans):
    for made in plans.values():
        topics = {t["id"]: t for t in made["topics"]}
        jobs_of = Counter(t["contact"] for t in made["topics"])
        for number in range(1, plan.SETS + 1):
            assert Counter(q["kind"] for q in made["asks"] if q["set"] == number) == plan.WRITE
        assert [q["set"] for q in made["asks"]] == sorted(q["set"] for q in made["asks"])
        assert len({q["id"] for q in made["asks"]}) == len(made["asks"])
        old = [q for q in made["asks"] if q["kind"] == "return"]
        assert len({q["topic"] for q in old}) == len(old)
        assert not any("beat" in topics[q["topic"]] for q in old)  # not in the conversation Poke sees
        recent = [q["topic"] for q in made["asks"] if q["kind"] == "follow-up" and q["hint"] != "short"]
        assert len(set(recent)) == len(recent) and all("beat" in topics[i] for i in recent)
        for number in range(1, plan.SETS + 1):
            ages = sorted(int(q["topic"][1:]) for q in old if q["set"] == number)
            assert ages[0] < 100 and ages[-1] > 1100  # from the oldest to the newest
        for q in made["asks"]:
            if q["kind"] == "new":  # nobody it could belong to
                assert q["about"]["job"] not in {t["job"] for t in topics.values()}
                assert q["about"]["contact"] is None or q["about"]["contact"] not in jobs_of
            elif q["hint"] == "contact":
                assert jobs_of[topics[q["topic"]]["contact"]] == 1  # the name alone settles it
            assert q["topic"] not in q["similar"]
            if q["kind"] == "follow-up" and topics[q["topic"]]["beat"] == "done":
                assert q["now"] in plan.AGAIN[4:6]


def test_similarity_preserves_every_qualifying_topic_in_order(plans):
    made = plans["ellen"]
    question = next(q for q in made["asks"] if q["topic"] and len(q["similar"]) > 5)
    topic = next(t for t in made["topics"] if t["id"] == question["topic"])
    scores = sorted(((plan._similar(topic, t), t["id"]) for t in made["topics"] if t != topic), reverse=True)
    assert question["similar"] == [i for score, i in scores if score >= 2]


def test_half_of_the_new_questions_name_nobody(plans):
    """Otherwise 'a name I have not seen means a new worker' would solve the test."""
    for made in plans.values():
        named = [q["about"]["contact"] is not None for q in made["asks"] if q["kind"] == "new"]
        assert sum(named) == len(named) / 2
