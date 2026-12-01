"""Waiting for a line with a time limit: one reader for the whole input, a timeout per take."""

import pyfect as fx
from pyfect import stream


@fx.fn
def show_next(lines: fx.Dequeue[str, fx.Done], limit: str):
    match (yield from lines.take().timeout_option(limit).result()):
        case fx.Ok(found):
            print("no line yet" if found is None else f"line: {found.value}")
        case fx.Err(fx.Done()):
            print("end of input")


@fx.gen
def program():
    text = yield from fx.Queue[str, fx.Done].unbounded()
    # The reader runs until the scope closes. At most 16 lines wait in its queue.
    lines = yield from stream.from_queue(text).split_lines().to_queue(capacity=16)

    yield from text.offer("hel")
    yield from show_next(lines, "20 millis")

    yield from text.offer("lo\n")
    yield from show_next(lines, "1 minute")

    yield from text.end()
    yield from show_next(lines, "1 minute")


fx.run_blocking(fx.scoped(program))
