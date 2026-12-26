import csv
from xml.etree import ElementTree

import pytest

from evals.overload import chronicle_report, panels, recall


@pytest.fixture
def study():
    data, rows = {}, {}
    for who, retention in (("one", ["linked", "task"]), ("two", ["unclear"])):
        data[who] = {"workers": ["Owner", "Other"], "questions": []}
        for i, label in enumerate(retention):
            qid = f"{who}-{i}"
            data[who]["questions"].append(
                dict(
                    id=qid,
                    kind="return",
                    right=["Owner"],
                    retention=label,
                    hint="thing",
                    status="waiting" if i else "done",
                    age_days=450,
                    cycles=51,
                )
            )
            for arm in recall.ARMS:
                for size in panels.SIZES:
                    for n in range(1, 4):
                        rows[f"{qid}/{arm}-{size}/{n}"] = {"gave_to": ["Owner"]}
    return data, rows


def test_estimates_are_paired_and_retention_counts_tasks_once(study, tmp_path):
    data, rows = study
    for qid in ("one-0", "one-1"):
        for n in range(1, 4):
            for arm in ("native", "matched"):
                rows[f"{qid}/{arm}-1000/{n}"] = {"gave_to": ["Other"]}
    rows["two-0/removed-100/1"] = {"gave_to": [], "stop_reason": "max_tokens"}
    rows["two-0/removed-100/2"] = {"gave_to": ["New"]}
    rows["two-0/removed-100/3"] = {"gave_to": []}
    results = chronicle_report.report(data, rows, tmp_path, "Test & rehearsal")
    assert len(results) == 25
    assert all(r["trials"] == 9 and r["questions"] == 3 for r in results)
    removed = next(r for r in results if r["condition"] == "removed" and r["size"] == 100)
    assert removed["no_worker"] == removed["max_tokens"] == removed["duplicate"] == 1
    assert removed["accuracy"] == pytest.approx(6 / 9)
    chart = ElementTree.parse(tmp_path / "curves.svg")
    assert len(chart.findall(".//{*}circle")) == 25

    def read(file):
        with (tmp_path / file).open() as stream:
            return list(csv.DictReader(stream))

    effects = read("effects.csv")
    (primary,) = [r for r in effects if r["primary"] == "True"]
    assert primary["contrast"] == "native: 1000 minus 10"
    assert float(primary["change"]) == pytest.approx(-2 / 3)
    assert (float(primary["low"]), float(primary["high"])) == (-1, 0)  # whole people
    assert (primary["people"], primary["questions"], primary["pairs"]) == ("2", "3", "9")
    effects = {r["contrast"]: float(r["change"]) for r in effects}
    assert effects["oracle minus matched: change from 10 to 1000"] == pytest.approx(2 / 3)
    assert effects["matched minus native: change from 10 to 1000"] == 0

    retention = {(r["status"], r["retention"]): r for r in read("retention.csv")}
    assert retention["all", "linked"]["count"] == "1"
    assert float(retention["all", "linked"]["rate"]) == pytest.approx(1 / 3)
    assert float(retention["done", "unclear"]["rate"]) == 0.5
    assert retention["waiting", "task"]["low"] == ""  # one person
    assert retention["all", "absent"]["count"] == "0"
    linked = [r for r in read("slices.csv") if r["by"] == "retention" and r["group"] == "linked"]
    assert len(linked) == 25 and all(r["trials"] == "3" for r in linked)


def test_the_small_d_has_fewer_conditions_and_lists(study, tmp_path, capsys):
    data, rows = study
    arms, sizes = recall.ARMS[:4], (10, 1000)
    for person in data.values():
        person.update(arms=arms, sizes=sizes)
        for q in person["questions"]:
            del q["cycles"]  # nobody counted the rewrites of these summaries
    kept = {k: v for k, v in rows.items() if k.split("/")[1] in {f"{a}-{s}" for a in arms for s in sizes}}
    results = chronicle_report.report(data, kept, tmp_path, "Test")
    assert len(results) == 8 and "matched           100%    100%" in capsys.readouterr().out
    labels = [line.split(",")[1] for line in (tmp_path / "effects.csv").read_text().splitlines()]
    assert "oracle minus removed at 1000" in labels and not any("original" in x or " 100" == x[-4:] for x in labels)
    with pytest.raises(ValueError, match="separately"):
        chronicle_report.report({**data, "long": {"questions": [], "workers": []}}, kept, tmp_path, "Test")


@pytest.mark.parametrize("issue", ["missing", "foreign", "stopped"])
def test_report_never_drops_a_missing_or_bad_trial(study, tmp_path, issue):
    data, rows = study
    if issue == "missing":
        rows.pop("one-1/oracle-30/2")
    elif issue == "foreign":
        rows["two-0/native-10/4"] = {"gave_to": ["Owner"]}
    else:
        rows["one-0/removed-1000/3"]["stop_reason"] = "refusal"
    with pytest.raises(ValueError, match="trial"):
        chronicle_report.report(data, rows, tmp_path, "Test")
    assert not list(tmp_path.iterdir())
