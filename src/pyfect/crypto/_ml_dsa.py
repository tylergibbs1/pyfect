"""ML-DSA's parameter sets (FIPS 204) and their RFC 9881 encodings, shared by
``signature`` and ``key_format``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

type ParameterSet = Literal[44, 65, 87]


@dataclass(frozen=True, slots=True)
class Sizes:
    public_key: int
    signature: int
    expanded_key: int
    """The length of the expanded private key RFC 9881 allows beside the seed."""
    oid: int
    """The last arc of the OID 2.16.840.1.101.3.4.3.x."""


SIZES: Final[dict[ParameterSet, Sizes]] = {
    44: Sizes(public_key=1312, signature=2420, expanded_key=2560, oid=17),
    65: Sizes(public_key=1952, signature=3309, expanded_key=4032, oid=18),
    87: Sizes(public_key=2592, signature=4627, expanded_key=4896, oid=19),
}


def name(parameter_set: ParameterSet) -> str:
    return f"ML-DSA-{parameter_set}"


def identifier(parameter_set: ParameterSet) -> bytes:
    """The AlgorithmIdentifier, which has no parameters."""
    return bytes([48, 11, 6, 9, 96, 134, 72, 1, 101, 3, 4, 3, SIZES[parameter_set].oid])
