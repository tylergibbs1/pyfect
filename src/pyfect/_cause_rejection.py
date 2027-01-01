"""What a typed recovery that handles only some errors fails with when its
filter rejects the error it found (the end of Effect's ``catchFilterHandler``).
Shared by the effect, stream and channel recoveries.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pyfect.cause import Cause, Fail, Reason
from pyfect.result import Err, Result


def rejected_cause[E, X](
    cause: Cause[E], filter: Callable[[E], Result[Any, X]], first: Fail[E], rejection: X
) -> Cause[X]:
    """``cause``, whose first typed error ``filter`` rejected with
    ``rejection``. Each typed error becomes what ``filter`` rejects it with;
    a later one that ``filter`` accepts is dropped, as the recovery's type
    says it is handled. Defects, interruptions and annotations stay."""
    if len(cause.reasons) == 1 and rejection is first.error:
        unchanged: Cause[Any] = cause
        return unchanged
    reasons: list[Reason[X]] = []
    for reason in cause.reasons:
        if not isinstance(reason, Fail):
            reasons.append(reason)
            continue
        result = Err(rejection) if reason is first else filter(reason.error)
        if isinstance(result, Err):
            reasons.append(Fail(result.error, annotations=reason.annotations))
    return Cause(tuple(reasons))


__all__ = ["rejected_cause"]
