"""The counts docs/PARITY.md states, worked out from the rows and titles they count.

- §4's ``Counts after the merge: a N, b N, c done N, c kept N, c open N``, from each §4 row's
  class cell;
- §5's ``(N §4 rows, `<class>`)``, from the §4 rows whose class starts with ``<class>``;
- the M21, M20, 0.8.0 and M19 title counts (``_manifest_counts``), from the title manifests alone
  (``_effect_titles_*.py``);
- ``N titles NOT_PORTED, all open``, from the Effect checkout CI pins (``_effect_ref.py``): the
  titles no test ports that ``_effect_title_omissions.py`` files as ``NOT_PORTED``.

    uv run python tests/_parity_counts.py           # fail, naming each stale count
    uv run python tests/_parity_counts.py --write   # rewrite the counts from what they count

Without the Effect checkout that last count is left as it is and the run fails, saying how to
get one; the other counts are still checked or written. ``tests/test_parity_section4.py`` and
``tests/test_effect_titles.py`` fail on a stale count and say to run this.
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import _effect_ref
import _effect_titles_080
import _effect_titles_m19
from _effect_title_omissions import M20_AREAS, M21_AREAS, open_title_count
from _effect_titles import effect_files_in, unported_titles

PARITY = Path(__file__).resolve().parent.parent / "docs" / "PARITY.md"
WRITE = "uv run python tests/_parity_counts.py --write"
CLASSES = ("a", "b", "c done", "c kept", "c open")

_CELL = re.compile(r"(?<!\\)\|")
_CLASS_COUNTS = re.compile(
    r"Counts after the merge: a \d+, b \d+, c done \d+, c kept \d+, c open \d+"
)
_DECISION_COUNT = re.compile(r"\((\d+) §4 rows, `([^`]+)`\)")
_OPEN_TITLES = re.compile(r"(\d+) titles NOT_PORTED, all open")


_CODEGEN = "effect/test/schema/representation/"
"""Where M19's Codegen titles are."""


@dataclass(frozen=True)
class _ManifestCount:
    """A title count and the one place that states it: the text on either side of it."""

    name: str
    count: int
    before: str
    after: str

    @property
    def pattern(self) -> re.Pattern[str]:
        return re.compile(rf"(?<={re.escape(self.before)})\d+(?={re.escape(self.after)})")


def _titles(manifest: Mapping[str, tuple[str, ...]], under: str = "") -> int:
    return sum(len(titles) for path, titles in manifest.items() if path.startswith(under))


def _manifest_counts() -> tuple[_ManifestCount, ...]:
    """Each current count that comes from a title manifest. What a milestone has done (``the
    134 titles that were then missing``) is history and stays as written."""
    m21 = sum(_titles(area.TITLES) for area in M21_AREAS)
    m20 = sum(_titles(area.TITLES) for area in M20_AREAS)
    waiting = sum(_titles(titles) for titles in _effect_titles_080.TITLES.values())
    m19 = _effect_titles_m19.TITLES
    return (
        _ManifestCount(
            "M21 titles, in M21's paragraph",
            m21,
            "Effect UI family; ",
            " are open, listed by area in `tests/_effect_titles_m21_{",
        ),
        _ManifestCount(
            "M21 titles, in the open titles",
            m21,
            " titles NOT_PORTED, all open: ",
            " new in Effect 4.2.1 (M21, listed by area in `tests/_effect_titles_m21_*.py`)",
        ),
        _ManifestCount(
            "M20 titles, in M20's paragraph",
            m20,
            "titles that were then missing, ",
            " are open, listed by area in `tests/_effect_titles_m20_{",
        ),
        _ManifestCount(
            "0.8.0 titles, in M20's paragraph",
            waiting,
            "core}.py`; ",
            " are open until 0.8.0, listed by Effect change in `tests/_effect_titles_080.py`",
        ),
        _ManifestCount(
            "M20 titles, in the open titles",
            m20,
            "_m21_*.py`), ",
            " new in Effect 4.1.7 (M20, listed by area in `tests/_effect_titles_m20_*.py`)",
        ),
        _ManifestCount(
            "0.8.0 titles, in the open titles",
            waiting,
            "_m20_*.py`), ",
            " that wait for 0.8.0 (`tests/_effect_titles_080.py`)",
        ),
        _ManifestCount(
            "M19 titles, in the open titles",
            _titles(m19),
            "_080.py`), ",
            " new in Effect 4.1.5 (M19, listed by file in `tests/_effect_titles_m19.py`",
        ),
        _ManifestCount(
            "M19's Codegen titles, in the open titles",
            _titles(m19, _CODEGEN),
            "`tests/_effect_titles_m19.py`: Codegen's ",
            " schema-printer titles",
        ),
    )


class BadRow(ValueError):
    """A §4 row whose cells are not the header's."""


@dataclass(frozen=True)
class Row:
    line: int
    """Its line in docs/PARITY.md."""
    cells: tuple[str, ...]

    @property
    def feature(self) -> str:
        return self.cells[0]

    @property
    def kind(self) -> str:
        """The class cell: ``a``, ``b: <reason>``, ``c done``, ``c kept: <why>``, ..."""
        return self.cells[-1]


def _cells(line: str) -> tuple[str, ...]:
    return tuple(cell.strip() for cell in _CELL.split(line)[1:-1])


def section_four(text: str) -> list[Row]:
    """The rows of §4's table. Raises ``BadRow`` on a row with more or fewer cells than the
    header, naming its line: an unescaped ``|`` splits a cell even inside backticks."""
    start = text.index("## 4. Pythonic decisions")
    end = text.index("\n## 5.", start)
    first = text.count("\n", 0, start) + 1
    table = [
        (first + offset, line)
        for offset, line in enumerate(text[start:end].splitlines())
        if line.startswith("|")
    ]
    width = len(_cells(table[0][1]))
    rows = [Row(number, _cells(line)) for number, line in table[2:]]
    for row in rows:
        if len(row.cells) != width:
            raise BadRow(
                f"docs/PARITY.md:{row.line}: the §4 row {row.feature!r} has {len(row.cells)} "
                f"cells, not {width}. A `|` inside a cell, backticked or not, ends the cell: "
                "write it `\\|`."
            )
    return rows


def class_counts(rows: list[Row]) -> tuple[int, ...]:
    """How many rows each of ``CLASSES`` has."""
    found = Counter(row.kind.split(":")[0] for row in rows)
    return tuple(found[name] for name in CLASSES)


def _class_line(counts: tuple[int, ...]) -> str:
    return "Counts after the merge: " + ", ".join(
        f"{name} {count}" for name, count in zip(CLASSES, counts, strict=True)
    )


@dataclass(frozen=True)
class Rewrite:
    text: str
    stale: list[str]
    """One line per count that ``text`` changed: what it said and what it says now."""


def _replace(
    text: str, pattern: re.Pattern[str], new: Callable[[re.Match[str]], str]
) -> tuple[str, list[str]]:
    stale: list[str] = []

    def one(match: re.Match[str]) -> str:
        replacement = new(match)
        if replacement != match[0]:
            stale.append(f"{match[0]!r} should be {replacement!r}")
        return replacement

    return pattern.sub(one, text), stale


def rewrite(text: str, open_titles: int | None) -> Rewrite:
    """``text`` with its counts worked out again (the count of all open titles only when
    ``open_titles`` is given). Raises ``ValueError`` when a count it keeps is missing."""
    rows = section_four(text)
    if len(_CLASS_COUNTS.findall(text)) != 1:
        raise ValueError(f"docs/PARITY.md has no one {_CLASS_COUNTS.pattern!r}")
    text, stale = _replace(text, _CLASS_COUNTS, lambda _: _class_line(class_counts(rows)))

    def decision(match: re.Match[str]) -> str:
        count = sum(row.kind.startswith(match[2]) for row in rows)
        return f"({count} §4 rows, `{match[2]}`)"

    text, more = _replace(text, _DECISION_COUNT, decision)
    stale += more
    manifest_counts = _manifest_counts()
    # All of them at once: neighbours share text, so one edit can hide another count.
    misplaced = [
        f"{stated.name} ({found} times, not once): {stated.before}N{stated.after}"
        for stated in manifest_counts
        if (found := len(stated.pattern.findall(text))) != 1
    ]
    if misplaced:
        raise ValueError("\n".join(["docs/PARITY.md must state each count once:", *misplaced]))
    for stated in manifest_counts:
        text, more = _replace(text, stated.pattern, lambda _, count=stated.count: str(count))
        stale += [f"{stated.name}: {line}" for line in more]
    if open_titles is not None:
        if len(_OPEN_TITLES.findall(text)) != 1:
            raise ValueError(f"docs/PARITY.md has no one {_OPEN_TITLES.pattern!r}")
        text, more = _replace(
            text, _OPEN_TITLES, lambda _: f"{open_titles} titles NOT_PORTED, all open"
        )
        stale += more
    return Rewrite(text, stale)


def _open_titles() -> int | str:
    """The open title count, or why it can't be counted here."""
    try:
        checkout = _effect_ref.checkout()
    except (_effect_ref.NoCheckout, _effect_ref.WrongCommit) as missing:
        return f"the title count is not checked: {missing}"
    return open_title_count(unported_titles(effect_files_in(checkout)))


def main(argv: list[str]) -> int:
    write = argv == ["--write"]
    if argv not in ([], ["--write"]):
        print("usage: tests/_parity_counts.py [--write]", file=sys.stderr)
        return 2
    titles = _open_titles()
    done = rewrite(PARITY.read_text(), titles if isinstance(titles, int) else None)
    if write:
        PARITY.write_text(done.text)
    for line in done.stale:
        print(f"{'rewrote' if write else 'stale'}: {line}")
    if isinstance(titles, str):
        print(titles, file=sys.stderr)
        return 1
    if done.stale and not write:
        print(f"run `{WRITE}`", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
