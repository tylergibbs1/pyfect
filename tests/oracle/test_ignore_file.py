"""Ports of Effect's ``IgnoreFile.test.ts``. Each test's docstring is the Effect test
title, prefixed by its ``describe`` block; the generated ``gitignore`` and ``dockerignore``
cases are parametrized tests named by their source.

Python mappings: the linear-time titles measure how the work grows
(``_growth.assert_near_linear``) instead of Effect's 500 ms wall-clock bound; a failed
``dockerignore`` is an ``Err`` holding an ``ignore_file.ParseError`` (Effect's
``IgnoreFileParseError``).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import NamedTuple

import pytest
from _growth import assert_near_linear

from pyfect import ignore_file
from pyfect import path_filter as pf
from pyfect.path_filter import PathFilter
from pyfect.result import Err, Ok


def _excludes(filter: PathFilter, path: str) -> bool:
    """The tables write directories with a trailing "/", which only this helper reads:
    ``PathFilter`` takes directory-ness as an option."""
    if path.endswith("/"):
        return pf.excludes(filter, path[:-1], directory=True)
    return pf.excludes(filter, path)


def _assert_ignores(filter: PathFilter, ignored: tuple[str, ...], kept: tuple[str, ...]) -> None:
    for path in ignored:
        assert _excludes(filter, path), f"expected to ignore {path!r}"
    for path in kept:
        assert not _excludes(filter, path), f"expected to keep {path!r}"


def _dockerignore(source: str) -> PathFilter:
    result = ignore_file.dockerignore(source)
    assert isinstance(result, Ok), result
    return result.value


class _GitCase(NamedTuple):
    source: str
    ignored: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()
    scope: str | None = None
    nested: tuple[str, str] | None = None

    @property
    def label(self) -> str:
        if self.nested:
            return json.dumps([self.source, *self.nested])
        return json.dumps([self.scope, self.source] if self.scope else self.source)


# Expectations from `git check-ignore --no-index` (git 2.54.0) against a fixture tree.
# Paths ending in "/" are directories.
_GIT_CASES = [
    _GitCase("node_modules\n!node_modules/keep.txt\n", ("node_modules/", "node_modules/keep.txt")),
    _GitCase("d/x\n!/d\n", ("d/x",), ("d/",)),
    _GitCase("/*\n!/foo\n/foo/*\n!/foo/bar\n", ("a", "foo/baz"), ("foo/", "foo/bar/", "foo/bar/x")),
    _GitCase(
        "vmlinux*\n",
        ("vmlinux.o", "arch/vmlinux.o", "arch/foo/kernel/sub/vmlinux.x"),
        ("arch/foo/kernel/vmlinux.lds",),
        nested=("arch/foo/kernel", "!/vmlinux*\n"),
    ),
    _GitCase("sub\n*.txt\n", ("sub/a.txt", "sub/sub"), ("a.txt", "sub/"), scope="sub"),
    _GitCase("x\n", ("[a]/x",), ("a/x",), scope="[a]"),
    _GitCase("hello.*\n", ("hello.c", "a/hello.c")),
    _GitCase("/hello.*\n", ("hello.c",), ("a/hello.c",)),
    _GitCase("doc/frotz/\n", ("doc/frotz/",), ("a/doc/frotz/",)),
    _GitCase("frotz/\n", ("a/frotz/",), ("b/frotz",)),
    _GitCase("foo/*\n", ("foo/bar",), ("foo/", "a/foo/bar")),
    _GitCase("abc/**\n", ("abc/x",), ("abc/",)),
    _GitCase("**/foo\n", ("foo", "a/b/foo")),
    _GitCase("a/**/b\n", ("a/b", "a/x/y/b")),
    _GitCase("a**b\n", ("axb",), ("ax/b",)),
    _GitCase("#x\n\\#y\n\\!z\n", ("#y", "!z"), ("#x",)),
    _GitCase("a\\ \nb \n", ("a ", "b"), ("a", "b ")),
    _GitCase("{a,b}\n", ("{a,b}",), ("a",)),
    _GitCase("[!a]\n", ("b",), ("a",)),
    _GitCase("c\\\n", (), ("c", "c\\")),
    _GitCase("\ufeffbom\r\ncrlf\r\n", ("bom", "crlf")),
    _GitCase("./foo\na//b\n[ab\n", (), ("foo", "a/b", "[ab")),
    _GitCase("*\n", (".env",)),
    _GitCase("[[:word:]]\n", (), ("_",)),
    # class names resolve as own keys, not through the prototype
    _GitCase("[[:toString:]]\n", (), ("t",)),
]


@pytest.mark.parametrize("case", _GIT_CASES, ids=[case.label for case in _GIT_CASES])
def test_gitignore(case: _GitCase) -> None:
    """gitignore / $label"""
    root = ignore_file.gitignore(case.source, scope=case.scope or "")
    filter = (
        pf.concat(root, ignore_file.gitignore(case.nested[1], scope=case.nested[0]))
        if case.nested
        else root
    )
    _assert_ignores(filter, case.ignored, case.kept)


# Documented deviations from Git: code-point matching, and "/" inside a bracket class.
# Git's result is kept next to ours so changing either is a deliberate edit.
_GIT_DEVIATIONS = [
    ("[x/]y\n", "xy", True, False),
    ("?\n", "é", False, True),
    ("[!a]x\n", "éx", False, True),
]


def test_gitignore_documented_deviations() -> None:
    """gitignore / documented deviations"""
    for source, path, _git, effect in _GIT_DEVIATIONS:
        assert _excludes(ignore_file.gitignore(source), path) == effect, (source, path)


# `TestMatches` and `matchTests` from moby/patternmatcher@5a6d8429a19bb6948a372ff19e86fe83599a04b7
# (patternmatcher_test.go), evaluated with `MatchesOrParentMatches`; BuildKit's walk agrees
# on every row. The two rows matching the path "/" are omitted because ignore paths are
# root-relative.
_DOCKER_REFERENCE = [
    ("**", "file", True),
    ("**", "file/", True),
    ("**/", "file", True),
    ("**/", "file/", True),
    ("**", "dir/file", True),
    ("**/", "dir/file", True),
    ("**", "dir/file/", True),
    ("**/", "dir/file/", True),
    ("**/**", "dir/file", True),
    ("**/**", "dir/file/", True),
    ("dir/**", "dir/file", True),
    ("dir/**", "dir/file/", True),
    ("dir/**", "dir/dir2/file", True),
    ("dir/**", "dir/dir2/file/", True),
    ("**/dir", "dir", True),
    ("**/dir", "dir/file", True),
    ("**/dir2/*", "dir/dir2/file", True),
    ("**/dir2/*", "dir/dir2/file/", True),
    ("**/dir2/**", "dir/dir2/dir3/file", True),
    ("**/dir2/**", "dir/dir2/dir3/file/", True),
    ("**file", "file", True),
    ("**file", "dir/file", True),
    ("**/file", "dir/file", True),
    ("**file", "dir/dir/file", True),
    ("**/file", "dir/dir/file", True),
    ("**/file*", "dir/dir/file", True),
    ("**/file*", "dir/dir/file.txt", True),
    ("**/file*txt", "dir/dir/file.txt", True),
    ("**/file*.txt", "dir/dir/file.txt", True),
    ("**/file*.txt*", "dir/dir/file.txt", True),
    ("**/**/*.txt", "dir/dir/file.txt", True),
    ("**/**/*.txt2", "dir/dir/file.txt", False),
    ("**/*.txt", "file.txt", True),
    ("**/**/*.txt", "file.txt", True),
    ("a**/*.txt", "a/file.txt", True),
    ("a**/*.txt", "a/dir/file.txt", True),
    ("a**/*.txt", "a/dir/dir/file.txt", True),
    ("a/*.txt", "a/dir/file.txt", False),
    ("a/*.txt", "a/file.txt", True),
    ("a/*.txt**", "a/file.txt", True),
    ("a[b-d]e", "ae", False),
    ("a[b-d]e", "ace", True),
    ("a[b-d]e", "aae", False),
    ("a[^b-d]e", "aze", True),
    (".*", ".foo", True),
    (".*", "foo", False),
    ("abc.def", "abcdef", False),
    ("abc.def", "abc.def", True),
    ("abc.def", "abcZdef", False),
    ("abc?def", "abcZdef", True),
    ("abc?def", "abcdef", False),
    ("a\\\\", "a\\", True),
    ("**/foo/bar", "foo/bar", True),
    ("**/foo/bar", "dir/foo/bar", True),
    ("**/foo/bar", "dir/dir2/foo/bar", True),
    ("abc/**", "abc", False),
    ("abc/**", "abc/def", True),
    ("abc/**", "abc/def/ghi", True),
    ("**/.foo", ".foo", True),
    ("**/.foo", "bar.foo", False),
    ("a(b)c/def", "a(b)c/def", True),
    ("a(b)c/def", "a(b)c/xyz", False),
    ("a.|)$(}+{bc", "a.|)$(}+{bc", True),
    (
        "dist/proxy.py-2.4.0rc3.dev36+g08acad9-py3-none-any.whl",
        "dist/proxy.py-2.4.0rc3.dev36+g08acad9-py3-none-any.whl",
        True,
    ),
    ("dist/*.whl", "dist/proxy.py-2.4.0rc3.dev36+g08acad9-py3-none-any.whl", True),
    ("**\n!util/docker/web", "util/docker/web/foo", False),
    ("**\n!util/docker/web\nutil/docker/web/foo", "util/docker/web/foo", True),
    (
        "**\n!dist/proxy.py-2.4.0rc3.dev36+g08acad9-py3-none-any.whl",
        "dist/proxy.py-2.4.0rc3.dev36+g08acad9-py3-none-any.whl",
        False,
    ),
    ("**\n!dist/*.whl", "dist/proxy.py-2.4.0rc3.dev36+g08acad9-py3-none-any.whl", False),
    ("abc", "abc", True),
    ("*", "abc", True),
    ("*c", "abc", True),
    ("a*", "a", True),
    ("a*", "abc", True),
    ("a*", "ab/c", True),
    ("a*/b", "abc/b", True),
    ("a*/b", "a/c/b", False),
    ("a*b*c*d*e*/f", "axbxcxdxe/f", True),
    ("a*b*c*d*e*/f", "axbxcxdxexxx/f", True),
    ("a*b*c*d*e*/f", "axbxcxdxe/xxx/f", False),
    ("a*b*c*d*e*/f", "axbxcxdxexxx/fff", False),
    ("a*b?c*x", "abxbbxdbxebxczzx", True),
    ("a*b?c*x", "abxbbxdbxebxczzy", False),
    ("ab[c]", "abc", True),
    ("ab[b-d]", "abc", True),
    ("ab[e-g]", "abc", False),
    ("ab[^c]", "abc", False),
    ("ab[^b-d]", "abc", False),
    ("ab[^e-g]", "abc", True),
    ("a\\*b", "a*b", True),
    ("a\\*b", "ab", False),
    ("a?b", "a☺b", True),
    ("a[^a]b", "a☺b", True),
    ("a???b", "a☺b", False),
    ("a[^a][^a][^a]b", "a☺b", False),
    ("[a-ζ]*", "α", True),  # noqa: RUF001
    ("*[a-ζ]", "A", False),
    ("a?b", "a/b", False),
    ("a*b", "a/b", False),
    ("[\\]a]", "]", True),
    ("[\\-]", "-", True),
    ("[x\\-]", "x", True),
    ("[x\\-]", "-", True),
    ("[x\\-]", "z", False),
    ("[\\-x]", "x", True),
    ("[\\-x]", "-", True),
    ("[\\-x]", "a", False),
    ("*x", "xxx", True),
]


def test_dockerignore_moby_patternmatcher_fixtures() -> None:
    """dockerignore / moby/patternmatcher fixtures"""
    for source, path, expected in _DOCKER_REFERENCE:
        assert _excludes(_dockerignore(source), path) == expected, (source, path)


class _DockerCase(NamedTuple):
    source: str
    ignored: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()


# Profile rows, checked against moby/patternmatcher@5a6d842 `ignorefile.ReadAll` followed by
# BuildKit's walk, tonistiigi/fsutil@ca65610: `MatchesUsingParentResults` applied from the
# root down. It skips a pattern that cannot change the result at a directory, so that
# pattern's match is not passed down.
_DOCKER_CASES = [
    _DockerCase("d/x\n!/d\n", ("d/x",), ("d/",)),
    _DockerCase(
        "node_modules\n!node_modules/keep.txt\n",
        ("node_modules/", "node_modules/x"),
        ("node_modules/keep.txt",),
    ),
    _DockerCase(
        "*.md\n!README*.md\nREADME-secret.md\n", ("x.md", "README-secret.md"), ("README.md",)
    ),
    _DockerCase(
        "*.md\nREADME-secret.md\n!README*.md\n", ("x.md",), ("README.md", "README-secret.md")
    ),
    _DockerCase("temp?\n", ("tempa",), ("a/tempa",)),
    _DockerCase("*/temp*\n", ("a/temp1",), ("temp1", "a/b/temp1")),
    _DockerCase("d\n!d/keep\nd\n", ("d/", "d/x"), ("d/keep",)),
    _DockerCase(
        "node_modules\n!node_modules/keep\n**/node_modules\n",
        ("node_modules/x",),
        ("node_modules/keep",),
    ),
    _DockerCase("a\n!a\na\n", ("a/", "a/x")),
    _DockerCase("#x\n  #y\n\\#z\n", ("#y", "#z"), ("#x",)),
    _DockerCase("\ufeffbom\r\ncrlf\r\n", ("bom", "crlf")),
    _DockerCase("./a\n/b\nc/\nd/../e\n.\n", ("a", "b", "c", "e"), ("d", "x")),
    _DockerCase("*\n!  keep\n", ("other",), ("keep",)),
    _DockerCase("[!a]x\n", ("ax", "!x"), ("bx",)),
    _DockerCase("{a,b}\n", ("{a,b}",), ("a",)),
    _DockerCase("*\n", (".env",)),
    _DockerCase("?\n", ("😀",)),
    _DockerCase("a**/b\n", ("a\r/b",), ("a\n/b",)),
    _DockerCase("**\n", ("a\nb",)),
    _DockerCase("**file\n", ("a\nfile", "dir/xfile")),
    _DockerCase("**file*\n", (), ("dir/xfile",)),
    _DockerCase("[[:digit:]]\n[[:word:]]x\n", ("7", "_x")),
]


@pytest.mark.parametrize(
    "case", _DOCKER_CASES, ids=[json.dumps(case.source) for case in _DOCKER_CASES]
)
def test_dockerignore(case: _DockerCase) -> None:
    """dockerignore / $label"""
    _assert_ignores(_dockerignore(case.source), case.ignored, case.kept)


def test_dockerignore_fails_where_the_reference_rejects_the_pattern() -> None:
    """dockerignore / fails where the reference rejects the pattern or leaks regexp syntax"""
    reference = ["!", "[", "[^", "[^bc", "a[", "a\\", "[]a]", "[-]", "[x-]", "[-x]", "[a-b-c]"]
    # `[*]` matches "]" and `a*\` matches "a$" in the reference; `[[:toString:]]` fails when
    # the reference compiles its expression
    leaks = ["\\d", "a^b*", "[*]", "[?]", "a*\\", "[[:foo:]]", "[[:toString:]]"]
    for source in (*reference, *leaks):
        assert isinstance(ignore_file.dockerignore(source), Err), source
    result = ignore_file.dockerignore("ok\n\n[\n")
    assert isinstance(result, Err)
    assert isinstance(result.error, ignore_file.ParseError)
    assert result.error.line == 3


def test_dockerignore_trims_whitespace_in_linear_time() -> None:
    """dockerignore / trims whitespace in linear time"""
    assert isinstance(ignore_file.dockerignore("x" + " " * 40_000 + "y"), Ok)

    def parsing(size: int) -> Callable[[], object]:
        source = "x" + " " * size + "y"
        return lambda: ignore_file.dockerignore(source)

    assert_near_linear(parsing, 5_000)


def test_dockerignore_matches_repeated_wildcards_in_linear_time() -> None:
    """dockerignore / matches repeated wildcards in linear time"""
    filter = _dockerignore("*a" * 30 + "b")
    assert not pf.excludes(filter, "a" * 5_000)

    def matching(size: int) -> Callable[[], bool]:
        path = "a" * size
        return lambda: pf.excludes(filter, path)

    assert_near_linear(matching, 500)


def test_rejects_a_scope_with_empty_dot_or_dot_dot_segments() -> None:
    """rejects a scope with empty, . or .. segments"""
    for scope in ("a//b", "./a", "a/.."):
        with pytest.raises(ValueError, match="scope"):
            ignore_file.gitignore("x\n", scope=scope)
    # even when the source has no rules
    with pytest.raises(ValueError, match="scope"):
        ignore_file.gitignore("", scope="..")


# --- pyfect's own ---------------------------------------------------------------


@pytest.mark.parametrize("separator", ["\x0b", "\x0c", "\x1c", "\x85", "\u2028"])
def test_only_a_line_feed_ends_a_line(separator: str) -> None:
    """``str.splitlines`` would also split at these; Git and Docker split only at ``\\n``."""
    git = ignore_file.gitignore(f"a{separator}b\n")
    assert pf.excludes(git, f"a{separator}b")
    assert not pf.excludes(git, "a")
    docker = _dockerignore(f"a{separator}b\n")
    assert pf.excludes(docker, f"a{separator}b")
    assert not pf.excludes(docker, "a")


def test_docker_trims_what_go_calls_space_not_what_python_does() -> None:
    """Go's ``TrimSpace`` keeps U+001C to U+001F and U+FEFF, which ``str.strip`` removes
    or keeps differently."""
    assert pf.excludes(_dockerignore("\x1cx"), "\x1cx")
    assert pf.excludes(_dockerignore("\u3000x\xa0"), "x")
    assert not pf.excludes(_dockerignore("x\ufeff"), "x")


def test_docker_escapes_reject_non_ascii_digits_and_letters() -> None:
    """``str.isalnum`` takes non-ASCII digits; Go rejects any non-ASCII escape."""
    for source in ("\\٣", "\\é"):
        result = ignore_file.dockerignore(source)
        assert isinstance(result, Err)
        assert "not a valid escape" in result.error.message
    assert isinstance(ignore_file.dockerignore("\\d"), Err)
    escaped = _dockerignore("a\\.b")
    assert pf.excludes(escaped, "a.b")
    assert not pf.excludes(escaped, "aXb")


def test_parse_error_carries_the_trimmed_line() -> None:
    result = ignore_file.dockerignore("  a^  ")
    assert isinstance(result, Err)
    assert (result.error.line, result.error.pattern) == (1, "a^")
    assert str(result.error) == result.error.message
