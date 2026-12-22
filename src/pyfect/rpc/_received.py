"""What a connection receives in place of a message it could not read."""

from __future__ import annotations

from dataclasses import dataclass

from pyfect.rpc.message import RequestId


@dataclass(frozen=True, slots=True)
class TooLarge:
    """A message over the size limit, which was for the request ``request_id``. Only that
    request fails: the messages after it are read."""

    tag: str
    request_id: RequestId
    error: Exception


@dataclass(frozen=True, slots=True)
class Undecodable:
    """Data that is no message. ``is_last`` when the parser lost its place, so that nothing after
    it can be read and the connection is of no more use."""

    error: Exception
    is_last: bool


__all__ = ["TooLarge", "Undecodable"]
