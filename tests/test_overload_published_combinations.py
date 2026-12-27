"""The 615dabb combination results are an offline archive, independent of current card runs."""

import hashlib
import json

import pytest

from evals.overload import __main__ as cli, cards, jobs, models, plan, poke, published_combinations


def test_published_combinations_can_only_score_the_original_study():
    for command in ("run", "cards"):
        with pytest.raises(SystemExit):
            cli.parser().parse_args([command, "--rehearse", "--cap", "1", "--published-combinations"])
    for option in ("--published-check", "--historical-check"):
        with pytest.raises(SystemExit):
            cli.parser().parse_args(["score", option, "--published-combinations"])
    for args in (["--rehearse"], ["--list", "LRU"], ["--arms", "10"], ["--people", "ellen"], ["--tries", "1"]):
        with pytest.raises(ValueError, match="published-combinations"):
            cli.execute(cli.parser().parse_args(["score", "--published-combinations", *args]))


def test_published_rows_must_match_input_and_content_but_later_runs_can_coexist(tmp_path):
    path = tmp_path / "answers"
    task = {"key": "test", "print": "before"}
    row = {**task, "gave_to": ["Vista"]}
    digest = hashlib.sha256(json.dumps({"test": row}, sort_keys=True).encode()).hexdigest()
    later = dict(row, print="after")
    path.write_text(json.dumps(row) + "\n" + json.dumps(later))
    assert published_combinations._verified(path, [task], digest) == {"test": row}
    for wrong in (later, dict(row, gave_to=["Other"])):
        path.write_text(json.dumps(wrong))
        with pytest.raises(ValueError, match="615dabb"):
            published_combinations._verified(path, [task], digest)


def test_current_writer_does_not_load_old_cards(tmp_path):
    data = cli.cohort(cli.HERE, sorted(plan.group("test")))
    original = cards._tasks(data, published_combinations.CARD_PROTOCOL)
    rows = jobs.answers(cli.HERE / cards.FILE, original)
    assert len(rows) == 10000
    path = tmp_path / "archive.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows.values()))
    with pytest.raises(ValueError, match="0 of 10000"):
        cards.saved(path, data, models.HAIKU)


def test_archive_cannot_be_submitted_to_runner_even_without_a_check(tmp_path):
    task = {"key": "old", "print": "old", "input": {}, "archive": "615dabb"}
    with pytest.raises(ValueError, match="Archived"):
        jobs.run(tmp_path / "answers", [task], poke.route, models.HAIKU, tmp_path / "ledger", 1)
    assert not list(tmp_path.iterdir())
