"""Ports of Effect's ``TxRef.test.ts``.

Each test's docstring is the Effect test title. ``isTxRef`` is ``isinstance``.
"""

import pyfect as fx
from pyfect import testing


@testing.effect
def test_is_tx_ref_accepts_a_tx_ref_and_rejects_a_ref():
    """isTxRef accepts a TxRef and rejects a Ref"""
    assert isinstance((yield from fx.TxRef.make(0)), fx.TxRef)
    assert not isinstance((yield from fx.Ref.make(0)), fx.TxRef)
