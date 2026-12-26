"""The filler has to be as long as the names it replaces, in the model's own tokens."""

import json
import multiprocessing

import httpx
import pytest

from evals.overload import jobs, models, padding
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


def _tokens(model, text):
    """A name takes more tokens than a plain word, and a very long name takes far more."""
    return sum(len(line) // 3 if line.startswith("<agent") else len(line.split()) for line in text.splitlines())


@pytest.mark.parametrize("filler", FILLERS)
def test_every_page_is_as_long_as_the_full_list(monkeypatch, filler):
    """One measurement for everybody isn't enough, because each page keeps other names."""
    monkeypatch.setattr(models, "count", _tokens)
    names = [*NAMES[:990], *(f"Person {n} " + "Query " * 100 for n in range(990, 1000))]
    pages = {"short names": names[:10], "long names": names[-10:]}
    found = padding.measure(names, pages, filler, HAIKU)
    goal = found["list_tokens"]
    assert goal == _tokens(HAIKU, render(names)) and found["pages"]["short names"]["ratio"] > 1
    for page, kept in pages.items():
        saved = found["pages"][page]
        body = pad(names, kept, filler, saved["ratio"])
        assert saved["tokens"] == _tokens(HAIKU, body) and saved["print"] == jobs.fingerprint(body)
        assert padding.gap(found, page) == abs(saved["tokens"] / goal - 1) <= padding.CLOSE
    wrong = pad(names, pages["long names"], filler, found["pages"]["short names"]["ratio"])
    assert abs(_tokens(HAIKU, wrong) / goal - 1) > padding.CLOSE


def test_filler_that_never_fits(monkeypatch):
    marked = render([NAMES[0]])

    def stubborn(model, text):  # whatever is tried, a page with the first name comes out too long
        return 1000 if text == render(NAMES) or marked not in text else 1050

    monkeypatch.setattr(models, "count", stubborn)
    found = padding.measure(NAMES, {"bad": NAMES[:10], "good": NAMES[10:20]}, "neutral", HAIKU)
    assert set(found["pages"]) == {"good"} and padding.gap(found, "bad") > padding.CLOSE
    monkeypatch.setattr(models, "count", lambda model, text: 100 if text == render(NAMES) else 5)
    with pytest.raises(ValueError, match="does not get close"):
        padding.measure(NAMES, {"any": NAMES[:10]}, "neutral", HAIKU)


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
