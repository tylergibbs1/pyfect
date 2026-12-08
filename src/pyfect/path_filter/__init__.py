"""Which ``/``-separated, root-relative paths to keep, decided by an ordered list of
exclusion and inclusion rules without touching the file system (Effect's ``PathFilter``)::

    from pyfect import path_filter as pf

    sources = pf.select(["src/**/*.ts", "!**/*.test.ts"])
    pf.excludes(sources, "src/index.ts")       # False
    pf.excludes(sources, "src/index.test.ts")  # True

    built = pf.make([pf.exclude("dist", subtree="inherit"), pf.include("dist/index.d.ts")])
    built.excludes("dist/index.js")            # True

Pass a filter, a pattern list or rules to ``FileSystem.glob`` to find the paths it keeps,
or build one from ignore files with ``pyfect.ignore_file``.

Every rule applies to the paths strictly below its ``scope`` directory and matches them
relative to it. When several rules match a path the last one wins, except that nothing
inside a directory a ``barrier`` exclusion decided can be included again. A rule's
``subtree`` says what matching a directory means for the paths inside it:

- ``"barrier"``: if the rule decides the directory, everything inside is excluded by it,
  as with Git exclusions.
- ``"inherit"``: if the match changed the directory's result at that point in rule order,
  it counts for everything inside too, and later rules can still override it, as with
  Docker rules. A match that repeats the result so far (the second ``d`` in ``d``,
  ``!d/keep``, ``d``) does not.
- ``"self"``: the paths inside are left to their own rules, as with Git ``!`` lines.

A path no rule decides gets the filter's ``default``: filters built from rules or ignore
files keep it, a ``select``\\ion drops it. ``restrict`` combines a selection with ignore
rules, so that a path must pass both.

``match`` and ``excludes`` treat every ancestor of a path as a directory, and read ``\\``
as part of a name on every platform. ``FileSystem.glob`` uses each entry's own type
instead, so there a link to a directory never matches a ``directory_only`` rule. Invalid
patterns, scopes and paths raise ``ValueError`` when the rule or the call is made.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Literal, Never, Self, TypeIs, overload

from pyfect._pipe import pipe_one
from pyfect.glob._compile import compile as compile_glob
from pyfect.path_filter._engine import evaluator, leaves
from pyfect.path_filter._glob_matcher import is_relative_pattern, path_matcher
from pyfect.path_filter._rules import (
    ExcludeRule,
    ExcludeSubtree,
    IncludeRule,
    IncludeSubtree,
    PathMatcher,
    Rule,
    split_scope,
)

__all__ = [
    "ExcludeRule",
    "IncludeRule",
    "Input",
    "PathFilter",
    "PathMatcher",
    "Rule",
    "concat",
    "empty",
    "exclude",
    "excludes",
    "from_input",
    "include",
    "is_path_filter",
    "make",
    "match",
    "restrict",
    "select",
]

type Default = Literal["include", "exclude"]


class PathFilter:
    """An ordered list of rules that decides which paths to exclude (``make`` and
    ``select`` build one). Later rules take precedence, subject to ancestor barriers;
    ``default`` decides the paths no rule matches, and ``restrictions`` holds the further
    filters ``restrict`` added, which a path must also pass."""

    __slots__ = ("__weakref__", "default", "restrictions", "rules")

    rules: tuple[Rule, ...]
    default: Default
    """The result for a path no rule decides."""
    restrictions: tuple[PathFilter, ...]
    """Further filters a path must also pass, added by ``restrict``; none has restrictions
    of its own."""

    def __init__(
        self,
        rules: Iterable[Rule] = (),
        *,
        default: Default = "include",
        restrictions: Iterable[PathFilter] = (),
    ) -> None:
        self.rules = tuple(_check_rule(rule) for rule in rules)
        self.default = default
        self.restrictions = tuple(restrictions)
        if any(restriction.restrictions for restriction in self.restrictions):
            raise ValueError("a PathFilter restriction has no restrictions of its own")

    def concat(self, that: Input) -> PathFilter:
        """This filter's rules followed by ``that``'s (see ``path_filter.concat``)."""
        return concat(self, that)

    def restrict(self, by: Input) -> PathFilter:
        """The paths this filter keeps and ``by`` does not exclude (see
        ``path_filter.restrict``)."""
        return restrict(self, by)

    def match(self, path: str, *, directory: bool = False) -> Rule | None:
        """The rule that decides ``path`` (see ``path_filter.match``)."""
        return _match(self, path, directory)

    def excludes(self, path: str, *, directory: bool = False) -> bool:
        """Whether the filter excludes ``path`` (see ``path_filter.excludes``)."""
        return _excludes(self, path, directory)

    def pipe[B](self, f: Callable[[Self], B], /, *more: Never) -> B:
        return pipe_one(self, f, more)

    def to_json(self) -> dict[str, object]:
        return {
            "_id": "PathFilter",
            "rules": [
                {
                    "_tag": "Exclude" if isinstance(rule, ExcludeRule) else "Include",
                    "directoryOnly": rule.directory_only,
                    "scope": list(rule.scope),
                    "subtree": rule.subtree,
                }
                for rule in self.rules
            ],
            "default": self.default,
            "restrictions": [restriction.to_json() for restriction in self.restrictions],
        }

    def __repr__(self) -> str:
        return (
            f"PathFilter(rules={list(self.rules)!r}, default={self.default!r}, "
            f"restrictions={list(self.restrictions)!r})"
        )


type Input = PathFilter | str | Iterable[str | Rule]
"""What a filter is expected as: a filter, a pattern, or a list of patterns and rules. A
string includes paths, or excludes them after a leading ``!``; an input with one including
string is a selection, which drops the paths no rule decides."""


def _check_rule(rule: object) -> Rule:
    if not isinstance(rule, (ExcludeRule, IncludeRule)):
        raise TypeError(f"a PathFilter rule is an ExcludeRule or an IncludeRule, not {rule!r}")
    return rule


def is_path_filter(value: object) -> TypeIs[PathFilter]:
    """Whether ``value`` is a ``PathFilter``."""
    return isinstance(value, PathFilter)


def make(rules: Iterable[Rule]) -> PathFilter:
    """A filter of ``rules``, later rules taking precedence; it keeps the paths no rule
    decides."""
    return PathFilter(rules)


empty = PathFilter()
"""A filter without rules, which keeps every path."""


def _to_rules(items: Iterable[str | Rule], dot: bool) -> list[Rule]:
    return [
        (exclude(item[1:]) if item.startswith("!") else include(item, dot=dot))
        if isinstance(item, str)
        else _check_rule(item)
        for item in items
    ]


def from_input(input: Input) -> PathFilter:
    """``input`` as a filter. A filter comes back as it is. Strings become ``include``
    rules, whose wildcards skip names that start with ``.``, or ``exclude`` rules after a
    leading ``!``, which match them; write ``\\!`` for a literal ``!``. An input with one
    including string drops the paths no rule decides, as ``select`` does; any other keeps
    them, as ``make`` does."""
    if isinstance(input, PathFilter):
        return input
    items = [input] if isinstance(input, str) else list(input)
    selects = any(isinstance(item, str) and not item.startswith("!") for item in items)
    return PathFilter(_to_rules(items, False), default="exclude" if selects else "include")


def select(rules: str | Iterable[str | Rule], *, dot: bool = False) -> PathFilter:
    """A filter that keeps only the paths its rules include. Strings are patterns that
    include paths, or exclude them after a leading ``!`` (``\\!`` for a literal ``!``).
    ``dot`` says whether the wildcards of include strings match names that start with
    ``.``; ``!`` strings and rules match them unless built with ``dot=False``."""
    items = [rules] if isinstance(rules, str) else rules
    return PathFilter(_to_rules(items, dot), default="exclude")


def _to_matcher(pattern: str | PathMatcher, dot: bool | None) -> PathMatcher:
    if isinstance(pattern, PathMatcher):
        return pattern
    if not is_relative_pattern(pattern):
        raise ValueError(
            f'PathFilter patterns must be relative, without ".." segments or escaped "/": {pattern}'
        )
    return path_matcher(compile_glob([pattern], True if dot is None else dot))


def exclude(
    pattern: str | PathMatcher,
    *,
    directory_only: bool = False,
    scope: str = "",
    subtree: ExcludeSubtree = "barrier",
    dot: bool | None = None,
) -> ExcludeRule:
    """A rule that excludes the paths ``pattern`` matches. A string is a ``pyfect.glob``
    pattern anchored at ``scope`` (``*.log`` only directly inside it, ``**/*.log`` at any
    depth) whose wildcards match names that start with ``.`` unless ``dot`` is ``False``;
    a ``PathMatcher`` is used as it is. ``scope`` is a ``/``-separated directory relative
    to the root. ``subtree`` defaults to ``"barrier"``: nothing inside an excluded
    directory can be included again (``"inherit"`` allows later inclusions there,
    ``"self"`` leaves the paths inside undecided).

    An absolute pattern, one with a ``..`` segment or an escaped ``/``, and a scope with an
    empty, ``.`` or ``..`` segment raise ``ValueError``. A pattern naming only the root,
    such as ``.``, never matches."""
    return ExcludeRule(_to_matcher(pattern, dot), directory_only, split_scope(scope), subtree)


def include(
    pattern: str | PathMatcher,
    *,
    directory_only: bool = False,
    scope: str = "",
    subtree: IncludeSubtree = "self",
    dot: bool | None = None,
) -> IncludeRule:
    """A rule that includes the paths ``pattern`` matches, overriding earlier rules.
    Patterns, ``scope`` and ``dot`` work as in ``exclude``. ``subtree`` defaults to
    ``"self"``: including a directory does not include what is inside. With ``"inherit"``
    that is included too if the inclusion changed the directory's result, unless a later
    rule overrides it. An inclusion cannot override a ``"barrier"`` exclusion of an
    ancestor directory."""
    return IncludeRule(_to_matcher(pattern, dot), directory_only, split_scope(scope), subtree)


def _concat(self: Input, that: Input) -> PathFilter:
    left = from_input(self)
    right = from_input(that)
    if left.restrictions or right.restrictions:
        raise ValueError(
            "PathFilter.concat cannot combine restricted filters; restrict the combined rules "
            "instead"
        )
    if left.default != right.default:
        raise ValueError(
            "PathFilter.concat requires filters with the same default, not "
            f"{left.default} and {right.default}"
        )
    return PathFilter((*left.rules, *right.rules), default=left.default)


@overload
def concat(that: Input, /) -> Callable[[Input], PathFilter]: ...
@overload
def concat(self: Input, that: Input, /) -> PathFilter: ...
def concat(*args: Input) -> PathFilter | Callable[[Input], PathFilter]:
    """The rules of two filters, those of ``that`` taking precedence; ``concat(that)`` is
    the curried form. Either side may be any ``Input``; both must have the same
    ``default``, which the result keeps. Different defaults, or a filter with
    restrictions, raise ``ValueError``: use ``restrict`` to remove ignored paths from a
    selection, since an ignore file's ``!`` lines would add paths to it."""
    if len(args) == 1:
        that = args[0]
        return lambda self: _concat(self, that)
    return _concat(*args)


def _restrict(self: Input, by: Input) -> PathFilter:
    left = from_input(self)
    right = from_input(by)
    head = right if not right.restrictions else PathFilter(right.rules, default=right.default)
    return PathFilter(
        left.rules,
        default=left.default,
        restrictions=(*left.restrictions, head, *right.restrictions),
    )


@overload
def restrict(by: Input, /) -> Callable[[Input], PathFilter]: ...
@overload
def restrict(self: Input, by: Input, /) -> PathFilter: ...
def restrict(*args: Input) -> PathFilter | Callable[[Input], PathFilter]:
    """The paths ``self`` keeps and ``by`` does not exclude; ``restrict(by)`` is the
    curried form. Either side may be any ``Input``. The two are evaluated separately, so an
    inclusion in ``by`` (a ``!keep.log`` line in an ignore file) cannot add a path ``self``
    drops. Restrictions nest: every one of them must keep a path."""
    if len(args) == 1:
        by = args[0]
        return lambda self: _restrict(self, by)
    return _restrict(*args)


def _segments_of(path: str) -> list[str]:
    if not isinstance(path, str):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(f"a PathFilter path is a str, not {type(path).__name__}")
    segments: list[str] = []
    for segment in path.split("/"):
        if segment == "..":
            raise ValueError(f'PathFilter paths must not contain ".." segments: {path}')
        if segment not in ("", "."):
            segments.append(segment)
    return segments


def _decided(filter: PathFilter, decision: int) -> Rule | None:
    return filter.rules[decision] if decision >= 0 else None


def _match(self: PathFilter, path: str, directory: bool) -> Rule | None:
    segments = _segments_of(path)
    # the last restriction that excludes the path decides it, then `self`
    for restriction in reversed(self.restrictions):
        compiled = evaluator(restriction)
        decision = compiled.evaluate(segments, directory)
        if compiled.excluded(decision):
            return _decided(restriction, decision)
    return _decided(self, evaluator(self).evaluate(segments, directory))


@overload
def match(path: str, /, *, directory: bool = False) -> Callable[[PathFilter], Rule | None]: ...
@overload
def match(self: PathFilter, path: str, /, *, directory: bool = False) -> Rule | None: ...
def match(
    self: PathFilter | str, path: str | None = None, /, *, directory: bool = False
) -> Rule | Callable[[PathFilter], Rule | None] | None:
    """The rule that decides a ``/``-separated, root-relative path, or ``None`` when no
    rule does and the filter's ``default`` decides it; ``match(path)`` is the curried form.
    For a restricted filter, the last restriction that excludes the path decides it (even
    through its default), otherwise the filter itself does.

    Empty and ``.`` segments are dropped, so a trailing ``/`` does not mark a directory:
    pass ``directory=True``. Every ancestor counts as a directory. A ``..`` segment raises
    ``ValueError``."""
    if isinstance(self, str):
        curried = self
        return lambda filter: _match(filter, curried, directory)
    if path is None:
        raise TypeError("path_filter.match takes a path")
    return _match(self, path, directory)


def _excludes(self: PathFilter, path: str, directory: bool) -> bool:
    segments = _segments_of(path)
    return any(
        (compiled := evaluator(leaf)).excluded(compiled.evaluate(segments, directory))
        for leaf in leaves(self)
    )


@overload
def excludes(path: str, /, *, directory: bool = False) -> Callable[[PathFilter], bool]: ...
@overload
def excludes(self: PathFilter, path: str, /, *, directory: bool = False) -> bool: ...
def excludes(
    self: PathFilter | str, path: str | None = None, /, *, directory: bool = False
) -> bool | Callable[[PathFilter], bool]:
    """Whether the filter or one of its restrictions excludes a ``/``-separated,
    root-relative path, each applying its ``default`` to the paths no rule decides;
    ``excludes(path)`` is the curried form. Paths are read as ``match`` reads them."""
    if isinstance(self, str):
        curried = self
        return lambda filter: _excludes(filter, curried, directory)
    if path is None:
        raise TypeError("path_filter.excludes takes a path")
    return _excludes(self, path, directory)
