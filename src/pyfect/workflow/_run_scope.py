"""The scope of a workflow execution (Effect's ``workflow/internal/scope``)."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from pyfect.scope import CloseableScope


class RunScope(CloseableScope):
    """The scope of an execution, which the scopes of its runs fork from.
    The abandoned mark is here, so an engine need not retain the instance
    of every run to mark it."""

    __slots__ = ("_abandoned",)

    def __init__(self) -> None:
        super().__init__()
        self._abandoned = False

    def mark_abandoned(self) -> None:
        self._abandoned = True

    def for_replay_of(self, previous: CloseableScope) -> CloseableScope:
        """The scope of the run that replays the run of ``previous``: that
        same scope while nothing is registered on it, so replays do not add
        up, else a new one, which keeps the superseded run's compensations
        apart from the replay's."""
        if previous._parent is self and previous.is_empty:
            return previous
        return self.fork_unsafe()


def mark_run_abandoned(scope: CloseableScope) -> None:
    """Mark the execution of the run that owns ``scope``: the instance of an
    earlier run that shared the scope is not marked itself."""
    parent = scope._parent
    if isinstance(parent, RunScope):
        parent.mark_abandoned()


def is_run_abandoned(scope: CloseableScope) -> bool:
    """Whether the execution of the run that owns ``scope`` was abandoned."""
    parent = scope._parent
    return isinstance(parent, RunScope) and parent._abandoned


__all__ = ["RunScope", "is_run_abandoned", "mark_run_abandoned"]
