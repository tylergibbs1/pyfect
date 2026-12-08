"""Ports of the ``Effect.fn`` and ``tracing`` sections of Effect's
``Effect.test.ts``.

Each test's docstring is the Effect test title. ``Effect.fn("name")(body)``
is ``@fx.fn("name")``; ``Effect.fn(body)`` is ``@fx.fn`` (``fx.fn_untraced``).
Pipeables follow the body: ``fx.fn(body, p1, p2)``.

Adapted, with the reason:

- "should proxy body length": Python functions have no ``length``; the
  decorated functions keep the body's signature (``inspect.signature``).
- "should support self with pipeable arguments" and "untraced should support
  self with pipeable arguments": ``{ self }`` binds ``this``; in Python the
  body is a bound method.

Omitted, with the reason:

- ``StackCapture.test.ts`` (six titles on ``Error.stackTraceLimit``): a
  JavaScript stack costs an ``Error``; pyfect reads the caller's code
  object and line, which allocates no exception and has no limit to honour.

The ``tracing`` titles use ``run_blocking_exit`` for ``runForkWith(...)`` plus
``pollUnsafe``; an ``Exit`` is not an effect in pyfect, so "reuses the
original exit" checks that the failure keeps the cause it was given.
"""

import gc
import inspect
import weakref

import pyfect as fx
from pyfect import testing
from pyfect.cause import die
from pyfect.tracer import CurrentStackFrame, StackFrame, StackTrace


class _Input:
    pass


@testing.effect
def test_does_not_retain_arguments_in_the_stack_frame_of_forked_fibers():
    """does not retain arguments in the stack frame of forked fibers"""

    @fx.fn("start")
    def start(_input: _Input):
        yield from fx.never.fork()

    reference: list[weakref.ref[_Input]] = []

    def make_input() -> _Input:
        made = _Input()
        reference.append(weakref.ref(made))
        return made

    yield from start(make_input())
    gc.collect()
    assert reference[0]() is None


def test_should_proxy_body_length():
    """should proxy body length"""

    @fx.fn
    def traced(a: str, b: int):
        yield from fx.void
        return len(a) + b

    @fx.fn("named")
    def named(a: str, b: int, c: bool):
        yield from fx.void
        return len(a) + b if c else b

    def body(a: str, b: int):
        yield from fx.void
        return len(a) + b

    untraced = fx.fn_untraced(body, lambda eff: eff.map(lambda n: n))

    assert len(inspect.signature(traced).parameters) == 2
    assert len(inspect.signature(named).parameters) == 3
    assert len(inspect.signature(untraced).parameters) == 2


@testing.effect
def test_should_support_pipeable_arguments():
    """should support pipeable arguments"""

    def body(s: str):
        yield from fx.void
        return len(s)

    def with_args(eff: fx.Effect[int], *args: str) -> fx.Effect[list[int | str]]:
        return eff.map(lambda result: [result, *args])

    f = fx.fn(body, with_args)
    result = yield from f("a")
    assert result == [1, "a"]


@testing.effect
def test_should_support_self_with_pipeable_arguments():
    """should support self with pipeable arguments"""

    class Prefixed:
        prefix = "bound"

        def render(self, value: str):
            yield from fx.void
            return f"{self.prefix}:{value}"

    f = fx.fn(Prefixed().render, lambda eff: eff.map(str.upper))
    result = yield from f("value")
    assert result == "BOUND:VALUE"


@testing.effect
def test_untraced_should_support_self_with_pipeable_arguments():
    """untraced should support self with pipeable arguments"""

    class Prefixed:
        prefix = "bound"

        def render(self, value: str):
            yield from fx.void
            return f"{self.prefix}:{value}"

    body = Prefixed().render
    untraced = fx.fn_untraced(body, lambda eff: eff.map(str.upper))
    eager = fx.fn_untraced_eager(body, lambda eff: eff.map(str.upper))
    assert list(inspect.signature(untraced).parameters) == ["value"]
    assert (yield from untraced("value")) == "BOUND:VALUE"
    assert (yield from eager("value")) == "BOUND:VALUE"


@testing.effect
def test_should_reuse_the_definition_frame_across_calls():
    """should reuse the definition frame across calls"""

    @fx.fn("traced")
    def traced():
        return (yield from CurrentStackFrame())

    first = yield from traced()
    second = yield from traced()
    assert first is not None and second is not None
    assert first.parent is not None and second.parent is not None
    assert first.parent.name == "traced (definition)"
    assert "test_effect_fn.py" in (first.parent.stack() or "")
    assert first.parent.stack() == second.parent.stack()
    assert first.stack() != second.stack()


def test_terminal_root_failure_captures_stack_frame():
    """terminal root failure captures stack frame"""
    frame = StackFrame("root frame", lambda: None, None)
    ex = fx.run_blocking_exit(fx.fail("boom"), context=fx.Context.make(CurrentStackFrame, frame))
    assert isinstance(ex, fx.Failure)
    assert ex.cause.annotations.get_option(StackTrace) == fx.Some(frame)


@testing.effect
def test_caught_sandboxed_failure_captures_stack_frame():
    """caught sandboxed failure captures stack frame"""
    cause = yield from fx.fail_cause(die(Exception("boom"))).with_span("test span").sandbox().flip()
    assert cause.annotations.get_unsafe(StackTrace).name == "test span"


def test_failure_without_a_current_frame_has_no_stack_annotation_and_reuses_the_original_exit():
    """failure without a current frame has no stack annotation and reuses the original exit"""
    failure = fx.cause.fail("boom")
    ex = fx.run_blocking_exit(fx.fail_cause(failure))
    assert isinstance(ex, fx.Failure)
    assert ex.cause is failure
    assert ex.cause.annotations.get_option(StackTrace) is None


# --- Effect 4.2.1 -------------------------------------------------------------------------


def test_failure_keeps_the_stack_frame_of_the_innermost_traced_call():
    """failure keeps the stack frame of the innermost traced call"""

    @fx.fn("inner")
    def inner():
        return (yield from fx.fail("boom"))

    @fx.fn("outer")
    def outer():
        return (yield from inner())

    ex = fx.run_blocking_exit(outer())
    assert isinstance(ex, fx.Failure)
    assert ex.cause.annotations.get_unsafe(StackTrace).name == "inner"


@testing.effect
def test_should_skip_the_call_site_stack_when_capture_stack_trace_is_false():
    """should skip the call-site stack when captureStackTrace is false"""

    @fx.fn("traced", capture_stack_trace=False)
    def traced():
        span = yield from fx.current_span()
        frame = yield from CurrentStackFrame()
        assert frame is not None
        return span.name, frame

    @fx.fn("caller")
    def caller():
        return traced()

    span, frame = yield from caller()
    assert span == "traced"
    assert frame.name == "traced (definition)"
    assert "test_effect_fn.py" in (frame.stack() or "")
    assert frame.parent is not None
    assert frame.parent.name == "caller"

    @fx.fn(capture_stack_trace=False)
    def unnamed():
        frame = yield from CurrentStackFrame()
        assert frame is not None
        return frame

    assert (yield from unnamed()).name == "Effect.fn (definition)"
