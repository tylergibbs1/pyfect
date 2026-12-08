"""Evaluating a filter's rules one path segment at a time (Effect's
``internal/pathFilter.ts``). ``FileSystem.glob`` steps it down a directory tree;
``match`` and ``excludes`` step it along one path."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from weakref import WeakKeyDictionary

from pyfect.path_filter._rules import ExcludeRule, IncludeRule, PathMatcher, Rule


@dataclass(frozen=True, slots=True)
class Incremental[S]:
    """One matcher evaluated incrementally: each rule's state steps one segment at a
    time instead of rematching the whole path. It must agree with the matcher's
    ``match`` and ``matches_below``."""

    initial: S
    """The state at the rule's scope directory."""
    step: Callable[[S, str], S]
    accepts: Callable[[S, bool], bool]
    matches_below: Callable[[S], bool]
    """``False`` when nothing strictly inside the state's directory can match."""
    directory: bool
    """Whether ``accepts`` depends on whether the path is a directory."""
    step_explicit: Callable[[S, str], S] | None = None
    """``step`` through explicit segments only: the result never reaches below a link to a
    directory through ``**``. A matcher without it never follows such links."""
    literals: Callable[[S], Sequence[str] | None] | None = None
    """The only child names that can lead to a match, when there are finitely many, so a
    walk can look them up instead of listing the directory."""


_INCREMENTALS: WeakKeyDictionary[PathMatcher, Incremental[Any]] = WeakKeyDictionary()


def register[M: PathMatcher](matcher: M, incremental: Incremental[Any]) -> M:
    """Evaluate ``matcher`` incrementally with ``incremental`` from now on."""
    _INCREMENTALS[matcher] = incremental
    return matcher


def _join_path(path: str, name: str) -> str:
    return name if path == "" else f"{path}/{name}"


def from_matcher(matcher: PathMatcher, directory: bool = True) -> Incremental[str]:
    """Evaluates a matcher against scope-relative path strings."""
    below = matcher.matches_below
    return Incremental(
        initial="",
        step=_join_path,
        accepts=matcher.match,
        matches_below=(lambda _: True) if below is None else below,
        directory=directory,
    )


class _Pending:
    """A rule's position relative to its scope: ``depth`` scope segments entered, where
    ``depth == len(scope)`` is the scope directory itself."""

    __slots__ = ("depth",)

    def __init__(self, depth: int) -> None:
        self.depth = depth


_OUTSIDE = _Pending(-1)
"""Disjoint from the scope, or below a link the rule may not follow: the rule never
applies below."""

LINK_BASELINE = -2
"""An inherited baseline dropped below a link: the children start excluded, whatever the
filter's default."""


@dataclass(frozen=True, slots=True)
class _CompiledRule:
    include: bool
    inherit: bool
    barrier: bool
    directory_only: bool
    scope: tuple[str, ...]
    incremental: Incremental[Any]
    pending: tuple[_Pending, ...]


def _compile_rule(rule: Rule) -> _CompiledRule:
    return _CompiledRule(
        include=isinstance(rule, IncludeRule),
        inherit=rule.subtree == "inherit",
        barrier=isinstance(rule, ExcludeRule) and rule.subtree == "barrier",
        directory_only=rule.directory_only,
        scope=rule.scope,
        incremental=_INCREMENTALS.get(rule.matcher) or from_matcher(rule.matcher),
        pending=tuple(_Pending(depth) for depth in range(len(rule.scope) + 1)),
    )


@dataclass(frozen=True, slots=True)
class State:
    """The evaluation state of one directory."""

    rules: tuple[object, ...]
    """Each rule's matcher state, or its position relative to its scope."""
    inherited: int
    """The highest ``inherit`` hit passed down to the children, -1 for the filter's
    default, or ``LINK_BASELINE`` for an exclusion."""
    barrier: int
    """The barrier exclusion that decided this directory or an ancestor, or -1."""


@dataclass(frozen=True, slots=True)
class Below:
    """What the rules allow below a directory."""

    prune: bool
    """Whether nothing strictly inside can be anything but excluded."""
    reached: bool
    """Whether a rule reaches below on its own, rather than the filter's default keeping
    the descendants. Below a link, only such a rule follows it."""
    candidates: tuple[str, ...] | None
    """The only child names that can be kept, or ``None`` to list the directory."""


@dataclass(frozen=True, slots=True)
class Visit:
    """The evaluation of one entry."""

    state: State
    """The state for the entry's children."""
    decision: int
    """The index of the deciding rule, or a negative number for none."""
    excluded: bool
    below: Below


_PRUNED = Below(prune=True, reached=False, candidates=())


def _advance(rule: _CompiledRule, state: object, name: str, explicit: bool) -> object:
    step = rule.incremental.step_explicit if explicit else rule.incremental.step
    if not isinstance(state, _Pending):
        return _OUTSIDE if step is None else step(state, name)
    if state is _OUTSIDE:
        return _OUTSIDE
    if state.depth < len(rule.scope):
        return rule.pending[state.depth + 1] if rule.scope[state.depth] == name else _OUTSIDE
    return _OUTSIDE if step is None else step(rule.incremental.initial, name)


def _accepted(rule: _CompiledRule, state: object, directory: bool) -> bool:
    return (
        not isinstance(state, _Pending)
        and (directory or not rule.directory_only)
        and rule.incremental.accepts(state, directory)
    )


def _reachable(rule: _CompiledRule, state: object) -> bool:
    """Whether the rule may match something strictly inside the state's directory."""
    if not isinstance(state, _Pending):
        return rule.incremental.matches_below(state)
    if state is _OUTSIDE:
        return False
    return state.depth < len(rule.scope) or rule.incremental.matches_below(rule.incremental.initial)


def _literals(rule: _CompiledRule, state: object) -> Sequence[str] | None:
    """The child names through which the rule can match, if finitely many."""
    if isinstance(state, _Pending) and state.depth < len(rule.scope):
        return (rule.scope[state.depth],)
    literals = rule.incremental.literals
    if literals is None:
        return None
    return literals(rule.incremental.initial if isinstance(state, _Pending) else state)


class Evaluator:
    """A filter's rules compiled for stepping; one per filter (restrictions are separate
    filters)."""

    __slots__ = ("_compiled", "_default_excluded", "initial", "needs_directory", "root")

    initial: State
    root: Below
    """What the rules allow below the root."""
    needs_directory: bool
    """Whether any rule depends on whether an entry is a directory."""

    def __init__(self, rules: Sequence[Rule], default_excluded: bool) -> None:
        self._compiled = tuple(_compile_rule(rule) for rule in rules)
        self._default_excluded = default_excluded
        self.initial = State(tuple(rule.pending[0] for rule in self._compiled), -1, -1)
        self.root = self._below(self.initial.rules, -1)
        self.needs_directory = any(
            rule.directory_only or rule.incremental.directory for rule in self._compiled
        )

    def excluded(self, decision: int) -> bool:
        if decision >= 0:
            return not self._compiled[decision].include
        return decision == LINK_BASELINE or self._default_excluded

    def _below(self, states: Sequence[object], inherited: int) -> Below:
        """Descendants start from ``inherited``. An included baseline keeps them, so the
        directory must be listed; an excluded one gives way only to a later inclusion that
        can match below."""
        if not self.excluded(inherited):
            return Below(prune=False, reached=inherited >= 0, candidates=None)
        reached = False
        candidates: list[str] | None = []
        for i in range(max(inherited + 1, 0), len(self._compiled)):
            rule = self._compiled[i]
            if not rule.include or not _reachable(rule, states[i]):
                continue
            reached = True
            if candidates is not None:
                names = _literals(rule, states[i])
                if names is None:
                    candidates = None
                else:
                    candidates.extend(name for name in names if name not in (".", ".."))
        if not reached:
            return _PRUNED
        return Below(
            prune=False, reached=True, candidates=None if candidates is None else tuple(candidates)
        )

    def step(self, state: State, name: str, directory: bool, link: bool) -> Visit:
        """Steps into ``name``. ``directory`` is the entry's own kind; ``link`` marks a link
        to a directory, whose children only rules reaching it through explicit segments
        may keep."""
        if state.barrier != -1:
            return Visit(state, state.barrier, True, _PRUNED)
        compiled = self._compiled
        following: list[object] = []
        decision = inherited = state.inherited
        for i, rule in enumerate(compiled):
            value = _advance(rule, state.rules[i], name, False)
            following.append(value)
            if _accepted(rule, value, directory):
                # A fresh `inherit` hit passes down only if it changes the running decision,
                # as BuildKit's `MatchesUsingParentResults` does. `decision` is the highest
                # hit below `i` here.
                if rule.inherit and i > inherited and rule.include == self.excluded(decision):
                    inherited = i
                # `i` only grows, but an inherited hit may outrank it
                decision = max(decision, i)
        is_excluded = self.excluded(decision)
        if is_excluded and decision >= 0 and compiled[decision].barrier:
            return Visit(State(tuple(following), inherited, decision), decision, True, _PRUNED)
        children = following
        if link:
            # Inclusions follow the link only through explicit segments; exclusions keep
            # applying to every path
            children = [
                _advance(rule, state.rules[i], name, True) if rule.include else following[i]
                for i, rule in enumerate(compiled)
            ]
            # An inherited inclusion passes into the link only from an explicit hit on the
            # link itself
            if (
                inherited >= 0
                and compiled[inherited].include
                and not (
                    inherited != state.inherited
                    and _accepted(compiled[inherited], children[inherited], directory)
                )
            ):
                inherited = LINK_BASELINE
        return Visit(
            State(tuple(children), inherited, -1),
            decision,
            is_excluded,
            self._below(children, inherited),
        )

    def evaluate(self, segments: Sequence[str], directory: bool) -> int:
        """Root-relative segments, every ancestor a directory: the deciding rule's index,
        or a negative number for none."""
        state = self.initial
        decision = -1
        last = len(segments) - 1
        for i, segment in enumerate(segments):
            visit = self.step(state, segment, i < last or directory, False)
            decision = visit.decision
            if visit.state.barrier != -1:
                return decision
            state = visit.state
        return decision


class Filter(Protocol):
    """What the engine reads of a ``PathFilter``."""

    @property
    def rules(self) -> tuple[Rule, ...]: ...
    @property
    def default(self) -> Literal["include", "exclude"]: ...
    @property
    def restrictions(self) -> tuple[Filter, ...]: ...


_EVALUATORS: WeakKeyDictionary[Filter, Evaluator] = WeakKeyDictionary()


def evaluator(filter: Filter) -> Evaluator:
    """The evaluator of a filter's own rules (not its restrictions), built once per
    filter."""
    found = _EVALUATORS.get(filter)
    if found is None:
        found = _EVALUATORS[filter] = Evaluator(filter.rules, filter.default == "exclude")
    return found


def leaves[F: Filter](filter: F) -> tuple[F | Filter, ...]:
    """The rule filters a path must pass: the filter itself, then its restrictions."""
    return (filter, *filter.restrictions)
