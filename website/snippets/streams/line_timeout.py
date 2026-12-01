"""Waiting for a line with a time limit: one reader for the whole input, a timeout per take."""

import pyfect as fx
from pyfect import stream


@fx.gen
def program():
    text = yield from fx.Queue[str].unbounded()
    # The reader runs until the scope closes. At most 16 lines wait in its queue.
    lines = yield from stream.from_queue(text).split_lines().to_queue(capacity=16)

    yield from text.offer("hel")
    print((yield from lines.take().timeout_option("20 millis")))

    yield from text.offer("lo\n")
    print((yield from lines.take()))


fx.run_blocking(fx.scoped(program).or_die())
