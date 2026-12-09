"""An entity admits a request in the step that finds it running (CLAUDE.md:
a thunk that claims state returns the result in the same step). The idle
reaper detaches entities from other fibers, so a send that finds the entity
in one step and admits the request in a later one can hand it to an entity
the reaper has just stopped, which interrupts it (Effect #11074).

The ported title "completes a request sent as the idle reaper wakes at every
interleaving" shifts the interleaving by step budget only. This sweeps the
sender's offset from the reaper's wake-up too, a yield at a time, at the
budgets ``test_decided_results.py`` uses, so a send that admits a step after
its lookup is caught wherever the pause falls."""

import pytest
from oracle.test_sharding_active_teardowns import send_as_reaper_wakes

import pyfect as fx
from pyfect import testing
from pyfect.exit import Failure

_BUDGETS = (1, 2, 3, 31, 32, 33)
_OFFSETS = range(24)


# One test per budget: each sweep builds a runner per offset, about 10 ms
# apiece here and two to three times that on CI's runners, so the six budgets
# in one test came within a second of its 5 second budget there.
@pytest.mark.parametrize("budget", _BUDGETS)
@testing.effect
def test_a_request_sent_at_any_offset_from_the_reapers_wake_completes(budget: int):
    @fx.gen
    def body():
        failures: list[tuple[int, str]] = []
        for delay in _OFFSETS:
            exit_ = yield from send_as_reaper_wakes(budget, delay)
            if isinstance(exit_, Failure):
                failures.append((delay, str(exit_)))
        assert failures == []

    yield from body
