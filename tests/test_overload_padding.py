"""The filler has to be as long as the names it replaces, in the model's own tokens."""

import json
import multiprocessing

import httpx
import pytest

from evals.overload import models, padding
from evals.overload.models import HAIKU, Line
from evals.overload.padding import FILLERS, pad, render, words

NAMES = [f"Person {n} Query" for n in range(1000)]
NAMES[30], NAMES[500] = 'Mixed "quotes" & symbols', "Owner <A&B>"


@pytest.mark.parametrize("filler", FILLERS)
@pytest.mark.parametrize("ratio", [0.6, 1.0, 1.7])
def test_kept_names_stay_where_they_were(filler, ratio):
    kept = [NAMES[n] for n in (999, 500, 0, 1, 250, 501, 880)]
    body = pad(NAMES, kept, filler, ratio)
    full, lines = render(NAMES).splitlines(), body.splitlines()
    assert len(lines) == len(full)
    before = filled = 0
    for name, old, new in zip(NAMES, full, lines):
        if name in kept:
            assert new == old
            assert abs(filled - before * ratio) <= 4  # as much filler as there should be, all the way down
        else:
            assert new and "<" not in new and name not in new
            before, filled = before + words(old), filled + len(new.split())
    assert '<agent name="Owner &lt;A&amp;B&gt;" />' in body


def test_a_full_list_needs_no_filler_and_wrong_names_are_refused():
    names = ["One", "Two"]
    assert pad(names, names[::-1], "neutral", 1) == render(names)
    for full, kept in ((names, ["Three"]), (names, ["One", "One"]), (names * 2, [])):
        with pytest.raises(ValueError, match="part of the full list"):
            pad(full, kept, "neutral", 1)


@pytest.mark.parametrize("filler", FILLERS)
def test_names_that_cost_more_tokens_get_more_filler(monkeypatch, filler):
    """Equal word counts were about 40% too short, because a name takes more tokens than a plain word."""

    def tokens(model, text):
        return 7 + sum(22 if line.startswith("<agent") else len(line.split()) for line in text.splitlines())

    monkeypatch.setattr(models, "count", tokens)
    found = padding.measure(NAMES, filler, HAIKU)
    assert found["ratio"] > 1.5 and found["list_tokens"] == 22_007
    padded = tokens(HAIKU, pad(NAMES, NAMES[:10], filler, found["ratio"]))
    assert padded == pytest.approx(found["list_tokens"], rel=2 * padding.CLOSE)


def test_filler_that_never_fits_is_an_error(monkeypatch):
    monkeypatch.setattr(models, "count", lambda model, text: 100 if "<agent" in text else 5)
    with pytest.raises(ValueError, match="does not get close"):
        padding.measure(NAMES, "neutral", HAIKU)


def test_counting_is_free_and_asks_anthropic(monkeypatch, tmp_path):
    sent = []

    async def send(self, request, **_):
        sent.append(request)
        return httpx.Response(200, json={"input_tokens": 123}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-a")
    monkeypatch.setattr(Line, "rehearse", None)
    ledger = models.Ledger(tmp_path / "s.jsonl", 1.0, multiprocessing.Value("d", 0.0))
    monkeypatch.setattr(Line, "ledger", ledger)
    assert models.count(HAIKU, "hello") == 123
    assert str(sent[0].url) == "https://api.anthropic.com/v1/messages/count_tokens"
    assert json.loads(sent[0].content) == {"model": HAIKU, "messages": [{"role": "user", "content": "hello"}]}
    assert ledger.total.value == 0 and not ledger.path.exists()
