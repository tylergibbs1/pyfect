"""Ports of Effect's ``PathFilter.test.ts``. Each test's docstring is the Effect test
title.

Python mappings: ``match`` returns the deciding rule, or ``None`` where Effect returns
``{ _tag: "None" }`` (the rule's class is Effect's ``_tag``); Effect's thrown ``Error`` is
a ``ValueError``; a ``PathMatcher`` is built from a function of the path and whether it is
a directory.
"""

from __future__ import annotations

from typing import Literal, NamedTuple

import pytest

from pyfect import path_filter as pf
from pyfect.path_filter import ExcludeRule, IncludeRule, PathMatcher, Rule

type Tag = Literal["Exclude", "Include", "None"]


def _exact(path: str) -> PathMatcher:
    return PathMatcher(lambda candidate, _directory: candidate == path)


def _e(path: str, subtree: Literal["barrier", "inherit", "self"]) -> ExcludeRule:
    return pf.exclude(_exact(path), subtree=subtree)


def _i(path: str) -> IncludeRule:
    return pf.include(_exact(path), subtree="self")


def _assert_match(found: Rule | None, tag: Tag, rule: Rule | None = None) -> None:
    """The deciding rule must be the very rule that was passed in."""
    found_tag = (
        "None" if found is None else "Exclude" if isinstance(found, ExcludeRule) else "Include"
    )
    assert found_tag == tag
    assert found is rule


class _Subtree(NamedTuple):
    label: str
    rules: list[Rule]
    d: tuple[Tag, int | None]
    dx: tuple[Tag, int | None]


_SUBTREES = [
    _Subtree("E(d, self)", [_e("d", "self")], ("Exclude", 0), ("None", None)),
    _Subtree("I(d/x); E(d, self)", [_i("d/x"), _e("d", "self")], ("Exclude", 1), ("Include", 0)),
    _Subtree(
        "E(d, barrier); I(d/x)", [_e("d", "barrier"), _i("d/x")], ("Exclude", 0), ("Exclude", 0)
    ),
    _Subtree("E(d, barrier); I(d)", [_e("d", "barrier"), _i("d")], ("Include", 1), ("None", None)),
    _Subtree("E(d, inherit); I(d)", [_e("d", "inherit"), _i("d")], ("Include", 1), ("Exclude", 0)),
]


@pytest.mark.parametrize("case", _SUBTREES, ids=[case.label for case in _SUBTREES])
def test_subtree_semantics(case: _Subtree) -> None:
    """$label"""
    filter = pf.make(case.rules)
    for path, directory, (tag, index) in (("d", True, case.d), ("d/x", False, case.dx)):
        expected = None if index is None else case.rules[index]
        _assert_match(pf.match(filter, path, directory=directory), tag, expected)


def test_later_rules_win_and_concat_appends() -> None:
    """later rules win and concat appends"""
    exclude = pf.exclude("a")
    include = pf.include("a")
    filter = pf.concat(pf.make([exclude]), pf.make([include]))
    assert pf.is_path_filter(filter)
    assert filter.rules == (exclude, include)
    assert pf.make([include]).pipe(pf.concat(pf.make([exclude]))).rules == (include, exclude)
    assert not pf.excludes(filter, "a")
    assert pf.make([include, exclude]).pipe(pf.excludes("a", directory=True))
    _assert_match(filter.pipe(pf.match("a")), "Include", include)
    _assert_match(pf.match(pf.empty, "a"), "None")


def test_accepts_rules_wherever_an_input_filter_is_expected() -> None:
    """accepts rules wherever an input filter is expected"""
    exclude = pf.exclude("a")
    include = pf.include("a")
    filter = pf.make([exclude])
    assert pf.from_input(filter) is filter
    assert pf.excludes(pf.from_input({exclude}), "a")
    assert pf.concat(filter, [include]).rules == (exclude, include)
    assert pf.concat([include], filter).rules == (include, exclude)


def test_applies_a_scoped_inclusion_below_an_inherited_exclusion() -> None:
    """applies a scoped inclusion below an inherited exclusion"""
    filter = pf.make([pf.exclude("d", subtree="inherit"), pf.include("keep", scope="d/sub")])
    assert pf.excludes(filter, "d/sub", directory=True)
    assert pf.excludes(filter, "d/keep")
    assert not pf.excludes(filter, "d/sub/keep")


def test_matches_string_patterns_as_glob_with_dot_files_and_directory_only() -> None:
    """matches string patterns as Glob, with dot files and directoryOnly"""
    filter = pf.make([pf.exclude("*/build", directory_only=True)])
    assert not pf.excludes(filter, "a/build")
    assert not pf.excludes(filter, "a/build/")
    assert pf.excludes(filter, "a/build", directory=True)
    assert pf.excludes(filter, "a/build/x")
    assert pf.excludes(filter, ".a//./build/x")
    assert not pf.excludes(pf.make([pf.exclude("*", dot=False)]), ".a")


def test_dies_on_dot_dot_paths_bad_scopes_and_non_relative_patterns() -> None:
    """dies on .. paths, bad scopes and non-relative patterns"""
    with pytest.raises(ValueError, match=r"\.\."):
        pf.excludes(pf.make([pf.exclude("b")]), "a/../b")
    for scope in ("a//b", "./a", "a/..", ".."):
        with pytest.raises(ValueError, match="scope"):
            pf.exclude("x", scope=scope)
        with pytest.raises(ValueError, match="scope"):
            pf.include("x", scope=scope)
    # validation precedes compilation, which drops a branch with `.` after `**`
    for pattern in (
        "/a",
        "//server/share",
        "../a",
        "a/../b",
        "**/../x",
        "src\\/x",
        "{**/src\\/x/.,a}",
        "**/\\.\\./.",
    ):
        with pytest.raises(ValueError, match="relative"):
            pf.exclude(pattern)
        with pytest.raises(ValueError, match="relative"):
            pf.include(pattern)


def test_reads_strings_as_include_patterns_or_exclude_patterns_after_bang() -> None:
    """reads strings as include patterns, or exclude patterns after `!`"""
    selection = pf.from_input("src/**")
    assert selection.default == "exclude"
    assert not pf.excludes(selection, "src/a")
    assert pf.excludes(selection, "b")
    # only `!` strings keep unmatched paths
    negated = pf.from_input(["!**/*.test.ts"])
    assert negated.default == "include"
    assert pf.excludes(negated, "a.test.ts")
    assert not pf.excludes(negated, "a.ts")
    # include strings skip dot names, `!` strings match them
    assert pf.excludes(pf.from_input("*.log"), ".x.log")
    assert pf.excludes(negated, ".x.test.ts")
    # `\!` is a literal `!`
    literal = pf.from_input("\\!name")
    assert not pf.excludes(literal, "!name")
    assert pf.excludes(literal, "name")
    # one include string makes a mixed input a selection
    mixed = pf.from_input(["a/**", pf.exclude("a/b")])
    assert mixed.default == "exclude"
    assert pf.excludes(mixed, "a/b")
    assert not pf.excludes(mixed, "a/c")
    assert pf.from_input([pf.include("a")]).default == "include"
    # an existing filter keeps its default
    selected = pf.select([pf.include("a")])
    assert pf.from_input(selected) is selected


def test_concat_appends_rules_of_filters_with_the_same_default() -> None:
    """concat appends rules of filters with the same default"""
    both = pf.concat(pf.select("a"), pf.select("b"))
    assert both.default == "exclude"
    assert len(both.rules) == 2
    assert not pf.excludes(both, "a")
    assert not pf.excludes(both, "b")
    assert pf.excludes(both, "c")
    x, y, z = (pf.make([pf.exclude(pattern)]) for pattern in ("x", "y", "z"))
    assert pf.concat(pf.concat(x, y), z).rules == pf.concat(x, pf.concat(y, z)).rules
    with pytest.raises(ValueError, match="same default"):
        pf.concat(pf.select("a"), pf.empty)
    with pytest.raises(ValueError, match="restricted"):
        pf.concat(pf.restrict(pf.select("a"), pf.empty), x)
    with pytest.raises(ValueError, match="restricted"):
        pf.concat(x, pf.restrict(pf.select("a"), pf.empty))


def test_the_type_system_and_constructors_refuse_invalid_rules() -> None:
    """Rules and filters validate what they are built from, whoever builds them."""
    matcher = _exact("a")
    with pytest.raises(ValueError, match="scope"):
        ExcludeRule(matcher, scope=("a", ".."))
    with pytest.raises(ValueError, match="scope"):
        IncludeRule(matcher, scope=("a/b",))
    with pytest.raises(TypeError, match="rule"):
        pf.make(["a"])  # pyright: ignore[reportArgumentType]
    with pytest.raises(TypeError, match="rule"):
        pf.from_input(b"a")  # pyright: ignore[reportArgumentType]
    with pytest.raises(TypeError, match="str"):
        pf.excludes(pf.empty, b"a")  # pyright: ignore[reportArgumentType]
    with pytest.raises(ValueError, match="restrictions"):
        pf.PathFilter(restrictions=[pf.restrict(pf.empty, pf.empty)])


def test_backslashes_are_part_of_a_name_on_every_platform() -> None:
    """Paths are ``/``-separated everywhere: a Windows separator is part of a name."""
    filter = pf.make([pf.exclude("a/*")])
    assert pf.excludes(filter, "a/b")
    assert not pf.excludes(filter, "a\\b")


def test_restrictions_nest_and_the_curried_forms_match_the_direct_ones() -> None:
    """``restrict`` flattens nested restrictions; every one must keep a path."""
    inner = pf.restrict("**", "!b/**")
    outer = pf.restrict(inner, pf.restrict(pf.empty, "!c/**"))
    assert len(outer.restrictions) == 3
    assert [pf.excludes(outer, path) for path in ("a", "b/x", "c/x")] == [False, True, True]
    assert pf.from_input("**").pipe(pf.restrict("!b/**")).excludes("b/x")
    assert pf.concat("!x")(pf.from_input("!y")).rules[1].subtree == "barrier"


def test_to_json_describes_the_rules() -> None:
    filter = pf.restrict(pf.select("a"), pf.make([pf.include("b", scope="d", subtree="inherit")]))
    assert filter.to_json() == {
        "_id": "PathFilter",
        "rules": [{"_tag": "Include", "directoryOnly": False, "scope": [], "subtree": "self"}],
        "default": "exclude",
        "restrictions": [
            {
                "_id": "PathFilter",
                "rules": [
                    {
                        "_tag": "Include",
                        "directoryOnly": False,
                        "scope": ["d"],
                        "subtree": "inherit",
                    }
                ],
                "default": "include",
                "restrictions": [],
            }
        ],
    }
