"""``RetryingExecution``: whether a run is inside ``activity.retry`` (Effect's
``workflow/internal/retry``)."""

from __future__ import annotations

from pyfect.context import Reference


class RetryingExecution(Reference[str | None], key="effect/workflow/Activity/RetryingExecution"):
    """The id of the execution whose ``activity.retry`` the current fiber is
    inside; ``None`` (none) by default. Under ``SuspendOnFailure`` a failure
    in there goes to the retry policy instead of suspending the execution."""

    @classmethod
    def default(cls) -> str | None:
        return None


__all__ = ["RetryingExecution"]
