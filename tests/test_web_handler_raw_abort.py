"""A raw async iterable body sent through ``response_to_web`` stops when the client aborts.

Effect's ``toWeb`` hands a raw body on as is; pyfect keeps the body under the abort signal,
so a client that goes away mid-stream stops the producer (an endless stream would otherwise
run forever). Only ``response_from_web(..., raw=True)`` opts out (Effect #11536).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from pyfect.http import server_response
from pyfect.http.abort import AbortController
from pyfect.http.web import WebResponse
from pyfect.http.web_handler import response_from_web, response_to_web


class _Endless:
    """An endless body that counts the chunks pulled and records whether it was closed."""

    def __init__(self) -> None:
        self.pulled = 0
        self.closed = False

    def __aiter__(self) -> _Endless:
        return self

    async def __anext__(self) -> bytes:
        if self.closed:
            raise StopAsyncIteration
        self.pulled += 1
        return b"x"

    async def aclose(self) -> None:
        self.closed = True


def test_an_aborted_client_stops_a_raw_streaming_body() -> None:
    body = _Endless()
    controller = AbortController()
    web = response_to_web(server_response.raw(body), signal=controller.signal)

    async def main() -> tuple[int, list[bytes]]:
        chunks: AsyncIterator[bytes] = web.chunks()
        await anext(chunks)
        controller.abort()
        for _ in range(10):
            await asyncio.sleep(0)
        at_abort = body.pulled
        rest: list[bytes] = []
        async for chunk in chunks:  # an unstopped body never ends: take a few and stop
            rest.append(chunk)
            if len(rest) == 3:
                break
        return at_abort, rest

    at_abort, rest = asyncio.run(main())
    assert body.closed
    assert rest == []
    assert body.pulled == at_abort


def test_raw_from_web_hands_the_body_on_without_the_signal() -> None:
    upstream_body = _Endless()
    upstream = WebResponse(upstream_body)
    web = response_to_web(response_from_web(upstream, raw=True), signal=AbortController().signal)
    assert web.body is upstream.body
