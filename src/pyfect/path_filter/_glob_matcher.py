"""``PathMatcher``s backed by a glob automaton (Effect's ``internal/glob.ts``, path filter
matchers): a filter steps the automaton's states one segment at a time, and its live
states answer ``matches_below`` and the literal names a walk can look up."""

from __future__ import annotations

import re
from collections.abc import Iterable

from pyfect.glob._compile import (
    Compiled,
    End,
    Literal,
    expand_braces,
    is_absolute,
    split_segments,
)
from pyfect.glob._match import States, accepts, can_descend, step, union
from pyfect.path_filter._engine import Incremental, register
from pyfect.path_filter._rules import PathMatcher


def _literal_names(compiled: Compiled, states: Iterable[int]) -> list[str] | None:
    """The names a set of states can step through, when every live state is a literal
    segment."""
    names: list[str] = []
    for state in states:
        node = compiled.nodes[state]
        if isinstance(node, Literal):
            names.append(node.value)
        elif not isinstance(node, End):
            return None
    return names


def _incremental(compiled: Compiled) -> Incremental[States]:
    # Names stepped here come from canonical paths, so none is an absolute root
    return Incremental[States](
        initial=compiled.initial,
        step=lambda states, name: union(step(compiled, states, name)),
        step_explicit=lambda states, name: step(compiled, states, name).explicit,
        accepts=lambda states, directory: accepts(compiled, states, directory),
        matches_below=lambda states: can_descend(compiled, states),
        literals=lambda states: _literal_names(compiled, states),
        directory=any(isinstance(node, End) and node.directory_only for node in compiled.nodes),
    )


def path_matcher(compiled: Compiled) -> PathMatcher:
    """A ``PathMatcher`` over ``compiled`` that a filter steps incrementally."""
    machine = _incremental(compiled)

    def run(path: str) -> tuple[States, bool]:
        state = machine.initial
        empty = True
        for name in path.split("/"):
            if name not in ("", "."):
                state = machine.step(state, name)
                empty = False
        return state, empty

    def match(path: str, directory: bool) -> bool:
        state, empty = run(path)
        return not empty and machine.accepts(state, directory)

    def matches_below(directory: str) -> bool:
        return machine.matches_below(run(directory)[0])

    return register(PathMatcher(match, matches_below), machine)


_ESCAPED = re.compile(r"\\(.)", re.DOTALL)


def is_relative_pattern(pattern: str) -> bool:
    """Whether every brace expansion of ``pattern`` is relative and names one path segment
    per entry below the root."""
    return names_segments(pattern, absolute=False)


def names_segments(pattern: str, *, absolute: bool) -> bool:
    """Whether no brace expansion of ``pattern`` has a ``..`` segment or an escaped ``/``, and
    unless ``absolute`` is allowed, none is absolute."""
    return all(
        (absolute or not is_absolute(expanded))
        and all(
            (decoded := _ESCAPED.sub(r"\1", segment)) != ".." and "/" not in decoded
            for segment in split_segments(expanded)
        )
        for expanded in expand_braces(pattern)
    )
