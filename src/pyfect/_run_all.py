"""``run_all``: every step runs, whatever an earlier one raised."""

from collections.abc import Callable, Iterable


def run_all[T](items: Iterable[T], f: Callable[[T], object]) -> None:
    """Run ``f`` for every item, then raise the first failure. For steps that must not
    skip one another: a waiter left suspended, a lifetime left open, an update missed."""
    failure: Exception | None = None
    for item in items:
        try:
            f(item)
        except Exception as error:
            if failure is None:
                failure = error
    if failure is not None:
        raise failure
