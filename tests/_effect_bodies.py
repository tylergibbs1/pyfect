"""The Effect test body each ported title was last reviewed against, as a hash.

The title guard (``test_effect_titles.py``) sees titles only, so when ``EFFECT_COMMIT`` moves, a
port whose upstream body changed keeps its old body without a word (#467). ``_effect_bodies.json``
records, for every title a pyfect test ports, a hash of its Effect test's text with comments and
formatting left out, and ``test_effect_bodies.py`` fails on each one that differs in the pinned
checkout (``_effect_ref.py``), and on a ported title the file doesn't record:

    uv run python tests/_effect_bodies.py                        # record new ports, drop gone ones
    uv run python tests/_effect_bodies.py --reviewed FILE...     # also accept FILE's changed bodies

``--reviewed`` takes Effect file paths under ``packages`` (or globs; none means every file), once
their ports have been read against the new bodies and brought up to date.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path

import _effect_ref
from _effect_test_calls import calls_in_source, skip_regex, skip_string
from _effect_titles import effect_files_in, ported_titles

MANIFEST = Path(__file__).with_name("_effect_bodies.json")
RECORD = "uv run python tests/_effect_bodies.py"

type Hashes = Mapping[str, Mapping[str, str]]
"""Effect test file (under ``packages``) to ported title to the hash of its test's body."""

_LITERAL_OR_COMMENT = re.compile(r"[\"'`/]")
_SPACE_BY_PUNCTUATION = re.compile(r" ?([^\w$ ]) ?")
_TRAILING_COMMA = re.compile(r",(?=[)\]}])")


def _without_comments(text: str) -> str:
    out: list[str] = []
    index = 0
    while match := _LITERAL_OR_COMMENT.search(text, index):
        out.append(text[index : match.start()])
        if (end := skip_regex(text, match.start())) > match.start():
            out.append(text[match.start() : end])
            index = end
        elif text.startswith("//", match.start()):
            end = text.find("\n", match.start())
            index = len(text) if end < 0 else end
        elif text.startswith("/*", match.start()):
            end = text.find("*/", match.start() + 2)
            index = len(text) if end < 0 else end + 2
        elif match.group() == "/":
            out.append("/")
            index = match.start() + 1
        else:
            index = skip_string(text, match.start())
            out.append(text[match.start() : index])
    out.append(text[index:])
    return "".join(out)


def body_hash(call: str) -> str:
    """The hash of an ``it`` / ``test`` call's text, the same however it is formatted or
    commented."""
    text = " ".join(_without_comments(call).split())
    text = _TRAILING_COMMA.sub("", _SPACE_BY_PUNCTUATION.sub(r"\1", text))
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def hashes_in_source(source: str, titles: Iterable[str]) -> dict[str, str]:
    """The body hash of each of ``titles`` in one TypeScript file. A title that several calls
    carry (under different ``describe`` blocks) hashes all of their bodies."""
    wanted = set(titles)
    bodies: dict[str, list[str]] = {}
    for title, call in calls_in_source(source):
        if title in wanted:
            bodies.setdefault(title, []).append(body_hash(call))
    return {title: body_hash("\n".join(found)) for title, found in sorted(bodies.items())}


def current_hashes(checkout: Path) -> dict[str, dict[str, str]]:
    """The body hash of every ported title in ``checkout``."""
    files = effect_files_in(checkout)
    return {
        path: hashes_in_source(files[path].read_text(), titles)
        for path, titles in sorted(ported_titles(files).items())
    }


@dataclass(frozen=True)
class Drift:
    """How the recorded hashes differ from the checkout's, as ``(file, title)`` pairs."""

    changed: list[tuple[str, str]]
    """Ported titles whose Effect body differs from the one their port was reviewed against."""
    unrecorded: list[tuple[str, str]]
    """Ported titles with no recorded body: new ports."""
    gone: list[tuple[str, str]]
    """Recorded titles that are no longer ported, or no longer in Effect."""


def drift(recorded: Hashes, current: Hashes) -> Drift:
    changed: list[tuple[str, str]] = []
    unrecorded: list[tuple[str, str]] = []
    gone: list[tuple[str, str]] = []
    for path in sorted(recorded.keys() | current.keys()):
        was = recorded.get(path, {})
        now = current.get(path, {})
        for title in sorted(was.keys() | now.keys()):
            if title not in now:
                gone.append((path, title))
            elif title not in was:
                unrecorded.append((path, title))
            elif was[title] != now[title]:
                changed.append((path, title))
    return Drift(changed, unrecorded, gone)


def refresh(
    recorded: Hashes, current: Hashes, reviewed: Iterable[str] = ()
) -> dict[str, dict[str, str]]:
    """The record of ``current``'s ported titles. A changed body keeps its recorded hash, still
    failing, unless its file matches one of the ``reviewed`` patterns."""
    patterns = tuple(reviewed)
    out: dict[str, dict[str, str]] = {}
    for path, hashes in sorted(current.items()):
        accept = any(fnmatch(path, pattern) for pattern in patterns)
        was = recorded.get(path, {})
        out[path] = {
            title: hash_ if accept or title not in was else was[title]
            for title, hash_ in sorted(hashes.items())
        }
    return out


def load(path: Path = MANIFEST) -> dict[str, dict[str, str]]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def dump(hashes: Hashes, path: Path = MANIFEST) -> None:
    text = json.dumps(hashes, indent=1, sort_keys=True, ensure_ascii=False)
    path.write_text(text + "\n", encoding="utf-8")


def changed_message(changed: list[tuple[str, str]], checkout: Path) -> str:
    files = sorted({path for path, _ in changed})
    return (
        f"{len(changed)} ported Effect titles' test bodies changed since their ports were last "
        "reviewed (EFFECT_COMMIT moved). Read each Effect test against its pyfect port and bring "
        f"the port up to date (`git -C {checkout} log -p -- packages/<file>` shows the change), "
        f"then record the review: `{RECORD} --reviewed {' '.join(files)}`\n"
        + "\n".join(f"{path}: {title!r}" for path, title in changed)
    )


def unrecorded_message(found: Drift) -> str:
    lines = [f"{path}: {title!r} (new port)" for path, title in found.unrecorded]
    lines += [f"{path}: {title!r} (no longer ported)" for path, title in found.gone]
    return (
        f"tests/_effect_bodies.json is out of date for {len(lines)} titles; run `{RECORD}`:\n"
        + "\n".join(lines)
    )


def main(argv: list[str]) -> int:
    if argv and argv[0] != "--reviewed":
        print(f"usage: {RECORD} [--reviewed [EFFECT_FILE...]]", file=sys.stderr)
        return 2
    reviewed = (argv[1:] or ["*"]) if argv else []
    try:
        checkout = _effect_ref.checkout()
    except (_effect_ref.NoCheckout, _effect_ref.WrongCommit) as missing:
        print(missing, file=sys.stderr)
        return 1
    recorded = load()
    current = current_hashes(checkout)
    written = refresh(recorded, current, reviewed)
    dump(written)
    done = drift(recorded, written)
    print(
        f"recorded {sum(map(len, written.values()))} ported titles' bodies: "
        f"{len(done.unrecorded)} new, {len(done.gone)} dropped, "
        f"{len(done.changed)} changed bodies accepted as reviewed"
    )
    left = drift(written, current).changed
    if left:
        print(changed_message(left, checkout), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
