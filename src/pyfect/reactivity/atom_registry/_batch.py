"""Batching (Effect's ``AtomRegistry.batch``): inside ``batch(f)``, nodes
that somebody observes are collected as they go stale, and listeners hear of
changes only once ``f`` returns and the collected nodes are rebuilt. The
others wait for their next read, as outside a batch. A change outside one that
reaches more than one dependent does the same (``fork``).

The batch state is per thread: a registry is used from the thread that
runs its scheduler.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pyfect.reactivity.atom_registry._node import Node


class _BatchState(threading.local):
    def __init__(self) -> None:
        # Observed nodes that go stale are collected, rather than rebuilt at once.
        self.collecting = False
        self.depth = 0
        self.stale: list[Node[Any]] = []
        # Ordered sets: the nodes whose listeners hear of this batch, and those whose
        # listeners are being told now (one set for each batch a listener is inside).
        self.notify: dict[Node[Any], None] = {}
        self.notifying: list[dict[Node[Any], None]] = []
        # Replaced by every write and refresh, so a read settles a node once for each.
        self.version: object = object()
        # The first failure met while settling, for the batch to raise.
        self.failure: Exception | None = None


state = _BatchState()


def batch(f: Callable[[], None]) -> None:
    """Run ``f``; observed dependents of what it changes are rebuilt, and
    listeners told, once it returns (also when it raises: what it changed is
    kept). An atom that nobody observes waits for its next read, as outside a
    batch, but a function atom (``atom.fn``) written in ``f`` always runs.

    Reading a derived atom in ``f`` gives a value that includes the changes
    made so far. A value written to a derived atom is kept unless one of its
    dependencies changes later in ``f``. Both can rebuild dependencies before
    ``f`` returns, and again if they change after that."""
    failures: list[Exception] = []

    def attempt(step: Callable[[], None]) -> None:
        try:
            step()
        except Exception as error:
            failures.append(error)

    outer = state.collecting
    state.collecting = True
    state.depth += 1
    try:
        attempt(f)
        if state.depth == 1:
            stale = state.stale
            while stale:
                # Down one branch before the next, as a change with one dependent goes, so
                # an atom is rebuilt before what it no longer reads.
                attempt(stale.pop().batch_rebuild)
            if state.failure is not None:
                failures.append(state.failure)
                state.failure = None
    finally:
        state.depth -= 1
        state.collecting = outer
    if state.depth == 0 and state.notify:
        # A listener that writes gets a batch of its own, done when its write returns.
        notify, state.notify = state.notify, {}
        state.notifying.append(notify)
        try:
            while notify:
                attempt(next(iter(notify)).notify)
        finally:
            state.notifying.pop()
    if failures:
        raise failures[0]


def fork(tell_children: Callable[[], None]) -> None:
    """A change outside a batch that reaches several dependents, which may share others:
    each is rebuilt once, from new values only, and then the listeners are told."""
    state.version = object()
    batch(tell_children)
