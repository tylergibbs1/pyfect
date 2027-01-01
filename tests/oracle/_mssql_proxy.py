"""A TCP proxy to a real SQL Server that delays one chosen transaction request.

Only the delay is made up: the server runs what it is sent, and answers the client's attention
(the cancel packet) itself. With ``encrypt=False`` a session is encrypted only while it logs in,
so the proxy can read the packets after that.

A client sends each request in one packet here and then waits, so each read is one packet.
"""

from __future__ import annotations

import contextlib
import select
import socket
import struct
import threading
from collections.abc import Generator
from typing import Literal

from _threaded_server import serving

type Operation = Literal["begin", "commit", "rollback", "save", "rollback to savepoint"]
type Held = Literal["request", "reply"]
"""What is held until the attention arrives:

- ``reply``: the server has run the request, and its answer waits.
- ``request``: the request waits, then goes to the server together with the attention, which
  can stop it before it has any effect."""

_BATCH, _ATTENTION, _TRANSACTION = 1, 6, 14
_WAITFOR = "WAITFOR ".encode("utf-16-le")
_TRANSACTION_REQUESTS: dict[int, Operation] = {5: "begin", 7: "commit", 8: "rollback"}


def _operation(packet: bytes) -> Operation | None:
    if packet[0] == _TRANSACTION:
        (headers,) = struct.unpack_from("<I", packet, 8)
        (kind,) = struct.unpack_from("<H", packet, 8 + headers)
        return _TRANSACTION_REQUESTS.get(kind)
    if packet[0] == _BATCH:
        if "ROLLBACK TRANSACTION ".encode("utf-16-le") in packet:
            return "rollback to savepoint"
        if "SAVE TRANSACTION ".encode("utf-16-le") in packet:
            return "save"
    return None


class Proxy:
    def __init__(self, host: str, port: int) -> None:
        self._server = (host, port)
        self._lock = threading.Lock()
        self._armed: tuple[Operation, Held] | None = None
        self.unanswered = threading.Event()
        """Set while a request waits for its cancel: one held, or a ``WAITFOR``."""
        self.port = 0
        self.sent: list[Operation] = []
        """The transaction requests of every client, in order."""

    def hold(self, operation: Operation, held: Held) -> None:
        """Delay the next ``operation``."""
        with self._lock:
            self._armed = (operation, held)

    def _claim(self, packet: bytes) -> Held | None:
        operation = _operation(packet)
        if operation is None:
            return None
        with self._lock:
            self.sent.append(operation)
            if self._armed is None or self._armed[0] != operation:
                return None
            held = self._armed[1]
            self._armed = None
        return held

    def serve(self, client: socket.socket, _stopping: threading.Event) -> None:
        """Pass one client's packets on until either side hangs up."""
        with contextlib.suppress(OSError), socket.create_connection(self._server) as server:
            held: Held | None = None
            request = b""
            while True:
                # An answer held back stays unread.
                sources = [client] if held == "reply" else [client, server]
                readable, _, _ = select.select(sources, [], [])
                if client in readable:
                    packet = client.recv(65536)
                    if not packet:
                        return
                    if held is None:
                        held = self._claim(packet)
                        if held is not None or _WAITFOR in packet:
                            self.unanswered.set()
                        if held == "request":
                            request = packet
                            continue
                    if packet[0] == _ATTENTION:
                        self.unanswered.clear()
                        packet = request + packet
                        held, request = None, b""
                    server.sendall(packet)
                elif server in readable:
                    answer = server.recv(65536)
                    if not answer:
                        return
                    client.sendall(answer)


@contextlib.contextmanager
def proxied(host: str, port: int) -> Generator[Proxy]:
    proxy = Proxy(host, port)
    with serving(proxy.serve) as running:
        proxy.port = running.port
        yield proxy


__all__ = ["Held", "Operation", "Proxy", "proxied"]
