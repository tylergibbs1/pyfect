"""``BigDecimal`` values pickled by pyfect 0.7.8 and earlier still load.

Up to 0.7.8 the normalize cache was a dataclass field, so a pickle carries the state
``[value, scale, _normalized]``; since then the cache is a slot outside the fields and new
pickles carry ``(value, scale)``. The bytes below were made with origin/main's
``pyfect.big_decimal`` before the change, at protocols 2 and 5.
"""

import copy
import dataclasses
import pickle

import pytest

from pyfect import big_decimal as bd
from pyfect.big_decimal import BigDecimal

# make(12300, 4): 1.2300, normalize never called.
_PLAIN_2 = b"\x80\x02cpyfect.big_decimal\nBigDecimal\nq\x00)\x81q\x01]q\x02(M\x0c0K\x04Neb."
_PLAIN_5 = (
    b"\x80\x05\x953\x00\x00\x00\x00\x00\x00\x00\x8c\x12pyfect.big_decimal\x94\x8c\nBigDecimal"
    b"\x94\x93\x94)\x81\x94]\x94(M\x0c0K\x04Neb."
)
# make(12300, 4) after normalize(): the cache holds 1.23.
_CACHED_2 = (
    b"\x80\x02cpyfect.big_decimal\nBigDecimal\nq\x00)\x81q\x01]q\x02(M\x0c0K\x04h\x00)\x81q"
    b"\x03]q\x04(K{K\x02h\x03ebeb."
)
_CACHED_5 = (
    b"\x80\x05\x95B\x00\x00\x00\x00\x00\x00\x00\x8c\x12pyfect.big_decimal\x94\x8c\nBigDecimal"
    b"\x94\x93\x94)\x81\x94]\x94(M\x0c0K\x04h\x02)\x81\x94]\x94(K{K\x02h\x05ebeb."
)
# make_normalized_unsafe(123, 2): the cache is the value itself.
_NORMALIZED_2 = b"\x80\x02cpyfect.big_decimal\nBigDecimal\nq\x00)\x81q\x01]q\x02(K{K\x02h\x01eb."
_NORMALIZED_5 = (
    b"\x80\x05\x953\x00\x00\x00\x00\x00\x00\x00\x8c\x12pyfect.big_decimal\x94\x8c\nBigDecimal"
    b"\x94\x93\x94)\x81\x94]\x94(K{K\x02h\x03eb."
)

_OLD = [
    pytest.param(_PLAIN_2, (12300, 4), id="plain-2"),
    pytest.param(_PLAIN_5, (12300, 4), id="plain-5"),
    pytest.param(_CACHED_2, (12300, 4), id="cached-2"),
    pytest.param(_CACHED_5, (12300, 4), id="cached-5"),
    pytest.param(_NORMALIZED_2, (123, 2), id="normalized-2"),
    pytest.param(_NORMALIZED_5, (123, 2), id="normalized-5"),
]


@pytest.mark.parametrize(("data", "fields"), _OLD)
def test_a_pickle_from_0_7_8_loads_with_its_value(data: bytes, fields: tuple[int, int]) -> None:
    loaded: BigDecimal = pickle.loads(data)
    value, scale = fields
    expected = bd.make(value, scale)
    assert (loaded.value, loaded.scale) == fields
    assert loaded == expected
    assert hash(loaded) == hash(expected)
    assert loaded.normalize() == bd.make(123, 2)
    assert loaded.normalize().scale == 2
    assert bd.sum_all([loaded, bd.make(1, 0)]) == bd.make(22300, 4)
    assert dataclasses.asdict(loaded) == {"value": value, "scale": scale}
    for copied in (copy.deepcopy(loaded), copy.copy(loaded), pickle.loads(pickle.dumps(loaded))):
        assert (copied.value, copied.scale) == fields
        assert copied.normalize() == bd.make(123, 2)


def test_new_pickles_copies_and_replace_keep_the_value() -> None:
    value = bd.make(12300, 4)
    value.normalize()
    for copied in (copy.deepcopy(value), pickle.loads(pickle.dumps(value, protocol=2))):
        assert (copied.value, copied.scale) == (12300, 4)
        assert copied == value and hash(copied) == hash(value)
    replaced = dataclasses.replace(value, scale=2)
    assert (replaced.value, replaced.scale) == (12300, 2)
    assert replaced.normalize() == bd.make(123, 0)
