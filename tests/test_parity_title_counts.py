"""docs/PARITY.md's title counts that come straight from a title manifest
(``_effect_titles_*.py``), so they are checked without the Effect checkout. Each was kept by
hand once, and one stayed wrong in a commit where the total beside it was right."""

from __future__ import annotations

import functools
import re
from pathlib import Path

import _effect_titles_080
import _effect_titles_m19
import _effect_titles_m20_ai
import _effect_titles_m21_ai
import _parity_counts
import pytest
from _parity_counts import PARITY, rewrite

# The name a failure gives each count, and the text on either side of its number.
PLACES = {
    "M21 titles, in M21's paragraph": (
        "Effect UI family; ",
        " are open, listed by area in `tests/_effect_titles_m21_{",
    ),
    "M21 titles, in the open titles": (
        " titles NOT_PORTED, all open: ",
        " new in Effect 4.2.1 (M21, listed by area in `tests/_effect_titles_m21_*.py`)",
    ),
    "M20 titles, in M20's paragraph": (
        "titles that were then missing, ",
        " are open, listed by area in `tests/_effect_titles_m20_{",
    ),
    "0.8.0 titles, in M20's paragraph": (
        "core}.py`; ",
        " are open until 0.8.0, listed by Effect change in `tests/_effect_titles_080.py`",
    ),
    "M20 titles, in the open titles": (
        "_m21_*.py`), ",
        " new in Effect 4.1.7 (M20, listed by area in `tests/_effect_titles_m20_*.py`)",
    ),
    "0.8.0 titles, in the open titles": (
        "_m20_*.py`), ",
        " that wait for 0.8.0 (`tests/_effect_titles_080.py`)",
    ),
    "M19 titles, in the open titles": (
        "_080.py`), ",
        " new in Effect 4.1.5 (M19, listed by file in `tests/_effect_titles_m19.py`",
    ),
    "M19's Codegen titles, in the open titles": (
        "`tests/_effect_titles_m19.py`: Codegen's ",
        " schema-printer titles",
    ),
}

each_place = pytest.mark.parametrize("name", PLACES)


@functools.cache
def _right() -> str:
    return rewrite(PARITY.read_text(), open_titles=None).text


def _split(text: str, name: str) -> tuple[str, str, str]:
    """``text`` before the count, the count, and ``text`` after it."""
    before, after = PLACES[name]
    [found] = re.finditer(rf"{re.escape(before)}(\d+){re.escape(after)}", text)
    return text[: found.start(1)], found[1], text[found.end(1) :]


@each_place
def test_a_wrong_count_is_named_and_is_all_a_rewrite_changes(name: str) -> None:
    text = _right()
    head, count, tail = _split(text, name)
    done = rewrite(f"{head}999{tail}", open_titles=None)
    assert done.stale == [f"{name}: '999' should be '{count}'"]
    assert done.text == text
    assert rewrite(done.text, open_titles=None).stale == []


@each_place
@pytest.mark.parametrize("change", ["before", "after", "spelled out", "removed", "twice"])
def test_a_count_that_is_not_in_its_one_place_fails(name: str, change: str) -> None:
    head, count, tail = _split(_right(), name)
    before, after = PLACES[name]
    text = {
        "before": f"{head.removesuffix(before)}reworded {count}{tail}",
        "after": f"{head}{count} reworded{tail.removeprefix(after)}",
        "spelled out": f"{head}many{tail}",
        "removed": f"{head.removesuffix(before)}{tail.removeprefix(after)}",
        "twice": f"{head}{count}{tail}\n{before}{count}{after}\n",
    }[change]
    with pytest.raises(ValueError) as raised:
        rewrite(text, open_titles=None)
    assert name in str(raised.value)


@pytest.mark.parametrize(
    ("titles", "entry", "names"),
    [
        pytest.param(
            _effect_titles_m21_ai.TITLES,
            ("a.test.ts", ("one", "two")),
            ["M21 titles, in M21's paragraph", "M21 titles, in the open titles"],
            id="m21",
        ),
        pytest.param(
            _effect_titles_m20_ai.TITLES,
            ("a.test.ts", ("one", "two")),
            ["M20 titles, in M20's paragraph", "M20 titles, in the open titles"],
            id="m20",
        ),
        pytest.param(
            _effect_titles_080.TITLES,
            (1, {"a.test.ts": ("one",), "b.test.ts": ("two",)}),
            ["0.8.0 titles, in M20's paragraph", "0.8.0 titles, in the open titles"],
            id="080",
        ),
        pytest.param(
            _effect_titles_m19.TITLES,
            ("a.test.ts", ("one", "two")),
            ["M19 titles, in the open titles"],
            id="m19",
        ),
        pytest.param(
            _effect_titles_m19.TITLES,
            ("effect/test/schema/representation/code.test.ts", ("one", "two")),
            ["M19 titles, in the open titles", "M19's Codegen titles, in the open titles"],
            id="m19-codegen",
        ),
    ],
)
def test_each_count_is_its_manifests(
    monkeypatch: pytest.MonkeyPatch,
    titles: dict[object, object],
    entry: tuple[object, object],
    names: list[str],
) -> None:
    """Two more titles in a manifest make its counts, and no other, two higher."""
    text = _right()
    monkeypatch.setitem(titles, *entry)
    expected = [
        f"{name}: '{count}' should be '{int(count) + 2}'"
        for name, count in ((name, _split(text, name)[1]) for name in names)
    ]
    assert sorted(rewrite(text, open_titles=None).stale) == sorted(expected)


def test_write_without_the_checkout_fixes_only_the_wrong_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = _right()
    wrong = text
    for name in PLACES:
        head, _, tail = _split(wrong, name)
        wrong = f"{head}999{tail}"
    parity = tmp_path / "PARITY.md"
    parity.write_text(wrong)
    monkeypatch.setattr(_parity_counts, "PARITY", parity)
    monkeypatch.setattr(_parity_counts, "_open_titles", lambda: "no checkout")

    assert _parity_counts.main([]) == 1
    assert parity.read_text() == wrong
    stale = capsys.readouterr()
    assert all(f"stale: {name}: '999'" in stale.out for name in PLACES)
    # The total still needs the checkout, so the run fails and says why.
    assert stale.err == "no checkout\n"

    for expected in (len(PLACES), 0):
        assert _parity_counts.main(["--write"]) == 1
        assert parity.read_text() == text
        assert capsys.readouterr().out.count("rewrote: ") == expected
