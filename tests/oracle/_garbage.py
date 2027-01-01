"""Waiting for objects to be collected, for the ports of Effect's retention tests."""

import gc
import weakref
from typing import Any

import pyfect as fx


def collected(references: list[weakref.ref[Any]]) -> fx.Effect[bool]:
    """Whether every referent is gone, collecting across scheduler turns as
    Effect's ``collectGarbage`` collects across jobs (up to 8): a turn's tasks
    stay referenced until it ends. It stops once they are gone: late in a full
    run a collection walks about 800k objects (0.26 s on CPython 3.14.4 here,
    slower on a CI runner), and 8 of them timed these tests out on Linux CI."""

    def gone() -> bool:
        return all(reference() is None for reference in references)

    @fx.gen
    def body():
        for _ in range(8):
            yield from fx.yield_now()
            gc.collect()
            if gone():
                return True
        return False

    return body
