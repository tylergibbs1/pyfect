"""``.gitignore`` and ``.dockerignore`` sources parsed into a ``PathFilter``, which matches
root-relative paths without touching the file system (Effect's ``IgnoreFile``)::

    from pyfect import ignore_file
    from pyfect import path_filter as pf

    ignored = ignore_file.gitignore("node_modules/\\n*.log\\n!keep.log\\n")
    pf.excludes(ignored, "src/debug.log")   # True
    pf.excludes(ignored, "keep.log")        # False

    sources = pf.restrict("**/*.ts", ignored)   # for FileSystem.glob

In both formats the last matching line wins and ``!`` adds an exception. Otherwise:

- Git lines apply below their ``scope`` directory. A line with a ``/`` other than a trailing
  one is anchored to the scope; any other matches a name at any depth. A trailing ``/``
  matches only directories. An exception cannot re-include a path inside an excluded
  directory.
- Docker lines are anchored at the build context root, ``**`` may appear anywhere, a
  trailing ``/`` is ignored, and an exception can re-include a path inside an excluded
  directory.

Callers find and read the files, and pass their text (decode bytes first: names are
matched by code point). For Git, combine them with ``path_filter.concat`` from lowest to
highest precedence: ``core.excludesFile``, ``.git/info/exclude``, then each ``.gitignore``
from the root down with its directory as ``scope``. For Docker, use
``<Dockerfile>.dockerignore`` next to the Dockerfile if there is one, else the context
root's ``.dockerignore``. Lines end at ``\\n`` (and a ``\\r`` before it) only, never at the
other line breaks ``str.splitlines`` knows.

Git compatibility has limits: names are matched by code point rather than byte, so ``?``
and negated classes such as ``[!a]`` match a non-ASCII character Git would not; a ``/``
inside a bracket class makes the line match nothing; matching is case-sensitive
(``core.ignorecase`` is not supported) and tracked files are not considered. Docker
patterns use ``/`` on every platform, and those Docker would read as regular expression
syntax fail with a ``ParseError`` (see ``dockerignore``).
"""

from __future__ import annotations

from dataclasses import dataclass

from pyfect.errors import TaggedError
from pyfect.glob._compile import from_nodes
from pyfect.ignore_file import _docker, _git
from pyfect.path_filter import PathFilter, exclude, include, make
from pyfect.path_filter._glob_matcher import path_matcher
from pyfect.path_filter._rules import split_scope
from pyfect.result import Err, Ok, Result

__all__ = ["ParseError", "dockerignore", "gitignore"]


@dataclass(eq=False)
class ParseError(TaggedError):
    """A ``.dockerignore`` pattern Docker rejects or reads as regular expression syntax:
    ``line`` is its 1-based line number (blank and comment lines counted), ``pattern`` the
    line without surrounding whitespace."""

    line: int
    pattern: str
    message: str

    def __str__(self) -> str:
        return self.message


def gitignore(source: str, *, scope: str = "") -> PathFilter:
    """The rules of a ``.gitignore`` source. ``scope`` is the ``/``-separated directory,
    relative to the root, that holds the file: lines apply only below it, and its segments
    match literally. A scope with an empty, ``.`` or ``..`` segment raises ``ValueError``.

    Lines are read as Git reads them: blank lines and lines starting with ``#`` are
    skipped, ``\\#`` and ``\\!`` escape a leading ``#`` or ``!``, and trailing spaces are
    dropped unless escaped with ``\\``. Only ``**/``, ``/**`` and ``/**/`` are special; any
    other ``**`` is a plain ``*``. Malformed lines, such as an unclosed ``[`` or a trailing
    ``\\``, match nothing, as in Git, and make no rule. Every other line becomes one rule,
    in order: an exclusion with ``subtree="barrier"``, or for a ``!`` line an inclusion
    with ``subtree="self"``."""
    # checked even when the source has no rules
    split_scope(scope)
    return make(
        include(matcher, directory_only=rule.directory_only, scope=scope, subtree="self")
        if rule.negated
        else exclude(matcher, directory_only=rule.directory_only, scope=scope, subtree="barrier")
        for rule in _git.parse(source)
        for matcher in (path_matcher(from_nodes(rule.nodes, {0}, True)),)
    )


def dockerignore(source: str) -> Result[PathFilter, ParseError]:
    """The rules of a ``.dockerignore`` source, or a ``ParseError`` where Docker rejects
    it (a lone ``!``, an unclosed ``[``).

    Lines are read as Docker reads them: a line starting with ``#`` is a comment,
    surrounding whitespace is trimmed, and each pattern is cleaned, so ``./a``, ``/a`` and
    ``a/`` all mean ``a``. ``**`` matches any run of characters, ``/`` included, wherever
    it appears. Every other line becomes one rule with ``subtree="inherit"``, in order: an
    exclusion, or for a ``!`` line an inclusion. As in BuildKit, a pattern that matches a
    directory applies to everything inside it, but only if it changes the directory's
    result at that point in the file: in ``d``, ``!d/keep``, ``d`` the third line does
    not, so ``d/keep`` is kept.

    Docker reads some patterns as Go regular expression syntax; they fail, and each has a
    working spelling: ``*`` or ``?`` inside a bracket class (write ``[\\*]``), a trailing
    backslash (write ``\\\\``), ``^`` outside a class (write ``\\^``), and a backslash
    before a letter, a digit or a non-ASCII character (drop the backslash). Unknown class
    names such as ``[[:foo:]]`` fail too; the known ones are ``alnum``, ``alpha``,
    ``ascii``, ``blank``, ``cntrl``, ``digit``, ``graph``, ``lower``, ``print``,
    ``punct``, ``space``, ``upper``, ``word`` and ``xdigit``, each negatable as
    ``[:^name:]``."""
    parsed = _docker.parse(source)
    if isinstance(parsed, _docker.DockerError):
        return Err(ParseError(parsed.line, parsed.pattern, parsed.message))
    return Ok(
        make(
            include(pattern.matcher, subtree="inherit")
            if pattern.exclusion
            else exclude(pattern.matcher, subtree="inherit")
            for pattern in parsed
        )
    )
