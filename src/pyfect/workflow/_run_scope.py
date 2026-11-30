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


def is_run_abandoned(scope: CloseableScope) -> bool:
    """Whether the execution of the run that owns ``scope`` was abandoned."""
    parent = scope._parent
    return isinstance(parent, RunScope) and parent._abandoned


__all__ = ["RunScope", "is_run_abandoned"]
