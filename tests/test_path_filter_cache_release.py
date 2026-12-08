"""``path_filter``'s weakly keyed tables keep nothing past their keys.

The engine keeps each matcher's incremental form and each filter's evaluator in a
``WeakKeyDictionary``; a value that reached its key (a closure over the matcher, an
evaluator holding the filter) would keep both alive forever (``tests/test_weak_tables.py``).
"""

from __future__ import annotations

import gc
import weakref

from pyfect import ignore_file
from pyfect import path_filter as pf
from pyfect.path_filter import PathMatcher
from pyfect.result import Ok


def test_a_dropped_filter_and_its_glob_matchers_are_freed() -> None:
    filter = pf.make([pf.exclude("a/**/b"), pf.include("a/*/c", scope="d")])
    assert pf.excludes(filter, "a/x/b")
    filters = weakref.ref(filter)
    matcher = weakref.ref(filter.rules[0].matcher)
    del filter
    gc.collect()
    assert filters() is None
    assert matcher() is None


def test_a_dropped_ignore_file_filter_is_freed() -> None:
    git = ignore_file.gitignore("*.log\n!keep.log\n")
    docker = ignore_file.dockerignore("d\n!d/keep\n")
    assert isinstance(docker, Ok)
    assert pf.excludes(git, "x.log")
    assert not pf.excludes(docker.value, "d/keep")
    refs = [weakref.ref(git), weakref.ref(docker.value), weakref.ref(docker.value.rules[0].matcher)]
    del git, docker
    gc.collect()
    assert [ref() for ref in refs] == [None, None, None]


def test_a_dropped_custom_matcher_is_freed() -> None:
    matcher = PathMatcher(lambda path, _directory: path == "a")
    filter = pf.restrict(pf.empty, pf.make([pf.exclude(matcher)]))
    assert pf.excludes(filter, "a")
    refs = [weakref.ref(matcher), weakref.ref(filter)]
    del matcher, filter
    gc.collect()
    assert [ref() for ref in refs] == [None, None]
