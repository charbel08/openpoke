"""In-place length controls, including retained workers on either side of a gap."""

from types import SimpleNamespace

import pytest

from evals.overload import padding
from evals.overload.padding import count, pad, render


def check_positions(names, retained, body, tokenizer=None):
    full = render(names)
    assert count(full, tokenizer) == count(body, tokenizer)
    rows = body.splitlines(keepends=True)
    assert len(rows) == len(names)
    for name, source, actual in zip(names, full.splitlines(keepends=True), rows):
        assert count(source, tokenizer) == count(actual, tokenizer)
        if name in retained:
            assert actual == source
            tag = render([name])
            assert count(full.partition(tag)[0], tokenizer) == count(body.partition(tag)[0], tokenizer)
        else:
            assert actual.strip() and "<" not in actual and ">" not in actual and name not in actual


@pytest.mark.parametrize("variant", ["neutral", "prose"])
def test_keeps_exact_rows_and_positions_in_full_order(variant):
    names = [f"Person {i} Query" for i in range(1000)]
    names[30] = 'Mixed "quotes" & symbols'
    names[500] = "Owner <A&B>"
    retained = [names[i] for i in (999, 500, 0, 1, 250, 501, 880)]
    body = pad(iter(names), reversed(retained), variant=variant)
    check_positions(names, retained, body)
    assert body == pad(names, retained, variant=variant)
    assert '<agent name="Owner &lt;A&amp;B&gt;" />' in body
    assert ("neutral" in body) == (variant == "neutral")


@pytest.mark.parametrize("variant", ["neutral", "prose"])
def test_local_tokenizer_matches_each_prefix_including_trailing_gaps(tmp_path, variant):
    tokenizers = pytest.importorskip("tokenizers")
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel({"?": 0}, unk_token="?"))
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.WhitespaceSplit()
    path = tmp_path / "tokenizer.json"
    tokenizer.save(str(path))
    names = ["Short", "Two Words", "Name With Four Words", "Green", "Blue", "Last Name"]
    retained = ["Blue", "Two Words"]
    body = pad(names, retained, path, variant)
    assert count(body, path) == 23
    check_positions(names, retained, body, path)


def test_empty_or_complete_panels_and_invalid_inputs():
    names = ["One", "Two"]
    assert pad(names, names[::-1]) == render(names)
    check_positions(names, [], pad(names, []))
    with pytest.raises(ValueError, match="variant"):
        pad(names, [], variant="invalid")
    for full, kept in ((names, ["Three"]), (names, ["One", "One"]), (names * 2, [])):
        with pytest.raises(ValueError, match="subset"):
            pad(full, kept)


@pytest.mark.parametrize("retained, error", [(["Third"], "prefix"), (["First"], "full roster")])
def test_cross_row_tokenization_drift_fails_closed(monkeypatch, retained, error):
    def encode(text, add_special_tokens):
        assert not add_special_tokens
        # A unit disappears across a row boundary, despite each isolated row matching.
        merged = "neutral" in text and text.count("\n") >= 2
        return SimpleNamespace(ids=range(len(text.split()) - int(merged)))

    monkeypatch.setattr(padding, "_tokenizer", lambda path: SimpleNamespace(encode=encode))
    with pytest.raises(ValueError, match=error):
        pad(["First", "Second", "Third"], retained, tokenizer_path="cross-row")
