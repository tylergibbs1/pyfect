"""``pipe_to_or_fail`` unwraps only the upstream failures it hid.

Upstream failures reach the downstream channel as ``Die(Done(cause))``; a
downstream defect that is a ``Done`` of anything but a cause is the
downstream's own and stays as it is (Effect's ``isUpstreamFailure``). An interrupt during
the downstream's cleanup does not stop them from being unwrapped.
"""

from collections.abc import Callable
from typing import Any, Never

import pyfect as fx
from pyfect import cause, channel, testing
from pyfect.testing import run_test as run


@testing.effect
def test_a_downstream_done_defect_that_hides_no_cause_stays_a_defect():
    defect = fx.Done(5)
    downstream: channel.Channel[Never, Never, Never, int] = channel.die(defect)
    ex = yield from channel.from_iterable([1]).pipe_to_or_fail(downstream).run_drain().exit()
    assert ex == fx.exit.die(defect)


def _interrupted_in_cleanup[A, E](
    make: Callable[[fx.Effect[None]], fx.Effect[A, E]],
) -> fx.Exit[A, E]:
    """How ``make(cleanup)`` ends when it is interrupted while ``cleanup``, which it runs as
    it fails, has not finished."""

    @fx.gen
    def program():
        started, finish = fx.Deferred[None](), fx.Deferred[None]()
        cleanup = started.succeed(None).and_then(finish.wait())
        fiber = yield from make(cleanup).fork()
        yield from started.wait()
        fiber.interrupt_as_unsafe(None)
        yield from finish.succeed(None)
        return (yield from fiber.await_exit())

    return run(program)


def test_pipe_to_or_fail_restores_upstream_failures_when_interrupted_during_cleanup():
    """Effect Channel.test.ts: pipeToOrFail restores upstream failures when interrupted
    during downstream cleanup (Effect-TS/effect#11964). The interrupted fiber skips the
    handler that would report the typed error, so the defect is what is left."""
    defect = RuntimeError("defect")

    def make(cleanup: fx.Effect[None]):
        def clean_up(_: object) -> fx.Effect[None]:
            return cleanup

        def transform(upstream: Any, _scope: object) -> fx.Effect[Any]:
            return fx.succeed(upstream.on_error(clean_up))

        source = channel.fail_cause(cause.fail("boom") + cause.die(defect))
        return source.pipe_to_or_fail(channel.from_transform(transform)).run_drain()

    assert _interrupted_in_cleanup(make) == fx.Failure(cause.die(defect) + cause.interrupt(None))


def test_stream_run_restores_upstream_failures_when_interrupted_during_sink_cleanup():
    """Effect Stream.test.ts: run - restores upstream failures when interrupted during sink
    cleanup (Effect-TS/effect#11964)."""

    def make(cleanup: fx.Effect[None]):
        return fx.stream.fail("StreamError").run(fx.sink.drain.on_exit(lambda _: cleanup))

    assert _interrupted_in_cleanup(make) == fx.Failure(
        cause.fail("StreamError") + cause.interrupt(None)
    )
