"""Ports of the ``clamp`` case of Effect's ``effect/test/Order.test.ts`` to pyfect's ``clamp``
methods. The rest of that file is ``key=`` functions here (docs/PARITY.md)."""

from dataclasses import dataclass
from typing import Any, Protocol

import pytest

from pyfect.big_decimal import BigDecimal
from pyfect.duration import Duration, millis
from pyfect.rational import Rational


class _Clamps(Protocol):
    def clamp(self, *, minimum: Any, maximum: Any) -> Any: ...


@dataclass(frozen=True)
class _Make:
    """A new, equal object for each call with the same ``n``."""

    of: type[Duration | BigDecimal | Rational]

    def __call__(self, n: int) -> _Clamps:
        if self.of is Duration:
            return millis(n)
        return BigDecimal(n, 0) if self.of is BigDecimal else Rational(n, 1)


@pytest.mark.parametrize("of", [Duration, BigDecimal, Rational])
def test_clamp_returns_the_value_itself_when_it_is_equal_to_a_bound(
    of: type[Duration | BigDecimal | Rational],
):
    """clamp returns the value itself when it is equal to a bound"""
    make = _Make(of)
    minimum, maximum = make(1), make(10)
    for value in (make(1), make(10)):
        assert value is not minimum
        assert value is not maximum
        assert value.clamp(minimum=minimum, maximum=maximum) is value

    equal_min, equal_max, at_equal = make(5), make(5), make(5)
    assert at_equal.clamp(minimum=equal_min, maximum=equal_max) is at_equal
    assert make(4).clamp(minimum=equal_min, maximum=equal_max) is equal_min
    assert make(6).clamp(minimum=equal_min, maximum=equal_max) is equal_max
