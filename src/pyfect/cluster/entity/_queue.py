"""An entity served from a mailbox queue (Effect's ``toLayerQueue``): its
behaviour takes requests from the queue and answers them with a
``Replier``."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Never, cast

from pyfect import exit as Exit
from pyfect._core import Effect
from pyfect._fiber import Fiber
from pyfect.cause import Cause
from pyfect.cluster.entity._handlers import EntityHandlers
from pyfect.cluster.entity._request import Request
from pyfect.effect import callback, from_exit, gen, sync, with_fiber
from pyfect.queue import Dequeue, Queue
from pyfect.scope import Scope, fork_scoped
from pyfect.stream import Stream, from_queue, unwrap
from pyfect.tracer import AnySpan, ParentSpan

if TYPE_CHECKING:
    from pyfect.cluster.entity._entity import Entity

type _Resume = Callable[[Effect[Any, Any]], None]


class Replier:
    """Answers the requests a queue-based entity takes. A streamed RPC is
    answered with a ``Stream`` or a ``Dequeue`` of its items."""

    __slots__ = ("_resumes", "_spans")

    def __init__(
        self,
        resumes: dict[int, tuple[Request[Any], _Resume]],
        spans: dict[int, tuple[Request[Any], AnySpan]],
    ) -> None:
        self._resumes = resumes
        self._spans = spans

    def with_parent_span(self, request: Request[Any]) -> _WithParentSpan:
        """For ``.pipe``: run an effect with the request's parent span, usually its RPC
        server span, as the parent of the spans made inside; unchanged when the request
        had none (tracing off). The span is the request's until its handler ends: a
        streamed reply's when the stream ends."""
        found = self._spans.get(id(request))
        return _WithParentSpan(None if found is None or found[0] is not request else found[1])

    def complete(self, request: Request[Any], exit: Exit.Exit[Any, Any]) -> Effect[None]:
        def run() -> None:
            found = self._resumes.pop(id(request), None)
            if found is not None:
                found[1](from_exit(exit))

        return sync(run)

    def succeed(self, request: Request[Any], value: object) -> Effect[None]:
        return self.complete(request, Exit.succeed(value))

    def fail(self, request: Request[Any], error: object) -> Effect[None]:
        return self.complete(request, Exit.fail(error))

    def fail_cause(self, request: Request[Any], cause: Cause[Any]) -> Effect[None]:
        return self.complete(request, Exit.Failure(cause))


class _WithParentSpan:
    __slots__ = ("span",)

    def __init__(self, span: AnySpan | None) -> None:
        self.span = span

    def __call__[A, E, R](self, effect: Effect[A, E, R]) -> Effect[A, E, R]:
        if self.span is None:
            return effect
        return effect.with_parent_span(self.span, capture_stack_trace=False)


type Behaviour[R] = Callable[[Dequeue[Request[Any], Never], Replier], Effect[Never, Never, R]]


def queue_handlers[R](
    entity: type[Entity], behaviour: Behaviour[R]
) -> Effect[EntityHandlers[Any, Any], Never, R | Scope]:
    """Handlers putting each request in a mailbox, with ``behaviour``
    forked into the current scope to answer them."""

    @gen
    def make():
        mailbox = yield from Queue[Request[Any], Never].unbounded()
        resumes: dict[int, tuple[Request[Any], _Resume]] = {}
        # Each pending request's parent span (its server span), for
        # ``Replier.with_parent_span``; dropped when its handler ends.
        spans: dict[int, tuple[Request[Any], AnySpan]] = {}

        def forget(request: Request[Any]) -> Effect[None]:
            def run() -> None:
                found = spans.get(id(request))
                if found is not None and found[0] is request:
                    del spans[id(request)]

            return sync(run)

        def offer(request: Request[Any]) -> Effect[Any, Any]:
            def register(resume: _Resume) -> None:
                mailbox.offer_unsafe(request)
                resumes[id(request)] = (request, resume)

            def start(fiber: Fiber[Any, Any]) -> Effect[Any, Any]:
                span = fiber.get_ref(ParentSpan)
                if span is not None:
                    spans[id(request)] = (request, span)
                return callback(register)

            return with_fiber(start)

        def enqueue(request: Request[Any]) -> Effect[Any, Any]:
            return offer(request).ensuring(forget(request))

        def stream_of(value: Any) -> Stream[Any, Any, Any]:
            if isinstance(value, Stream):
                return cast("Stream[Any, Any, Any]", value)
            return from_queue(cast("Dequeue[Any, Any]", value))

        def enqueue_stream(request: Request[Any]) -> Stream[Any, Any, Any]:
            return unwrap(offer(request).map(stream_of)).ensuring(forget(request))

        by_tag = {
            tag: enqueue_stream if rpc.is_stream else enqueue for tag, rpc in entity.rpcs.items()
        }

        def fail_all(cause: Cause[Any]) -> Effect[None]:
            def run() -> None:
                waiting = list(resumes.values())
                resumes.clear()
                for _, resume in waiting:
                    resume(from_exit(Exit.Failure(cause)))

            return sync(run)

        yield from fork_scoped(
            behaviour(mailbox, Replier(resumes, spans)).catch_cause(fail_all).interruptible()
        )
        return EntityHandlers[Any, Any](entity, by_tag)

    return make


__all__ = ["Behaviour", "Replier", "queue_handlers"]
