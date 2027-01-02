"""Ports of Effect's ``OtlpTracer.test.ts`` and the OTLP titles of
``Tracer.test.ts``.

Each test's docstring is the Effect test title. The instrumentation scope
is ``{"name": "pyfect", "version": <pyfect's version>}`` where Effect's is
``effect`` and Effect's version. ``span.end(start + 1n, exit)`` is
``span.end(start + 1, exit)`` in whole nanoseconds.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

import pyfect as fx
from pyfect import cause, config_provider, exit, layer
from pyfect._version import VERSION
from pyfect.http import body as http_body
from pyfect.layer import Layer
from pyfect.observability import otlp_exporter, otlp_serialization, otlp_tracer
from pyfect.observability.otlp_serialization import OtlpSerialization, OtlpSerializationService
from pyfect.observability.otlp_tracer import OtlpSpan, TraceData
from pyfect.tracer import ExternalSpan, NativeSpan, Span, SpanLink, Started

from ._otlp import Collector, client_layer, collector


def _capture(
    sampler: otlp_tracer.Sampler | None = None,
) -> tuple[Collector, Layer[otlp_exporter.Flusher]]:
    seen, http = collector()
    tracing = (
        otlp_tracer.layer(
            url="http://localhost:4318/v1/traces",
            resource={"service_name": "test", "service_version": "service-version"},
            export_interval="1 hour",
            sampler=sampler,
        )
        .pipe(layer.provide(otlp_serialization.layer_json))
        .pipe(layer.provide(client_layer(http)))
    )
    return seen, tracing


def _scope_spans(seen: Collector) -> list[dict[str, Any]]:
    return [body["resourceSpans"][0]["scopeSpans"][0] for body in seen.json()]


def _flush() -> fx.Effect[None, Any, Any]:
    return otlp_exporter.Flusher().flat_map(lambda flusher: flusher.flush)


def test_uses_effect_as_the_instrumentation_scope_not_the_service_name() -> None:
    """uses effect as the instrumentation scope, not the service name"""
    seen, tracing = _capture()

    @fx.gen
    def program():
        yield from fx.void.with_span("test")
        yield from _flush()

    fx.run_sync(program.pipe(layer.provide(tracing)))
    assert _scope_spans(seen)[0]["scope"] == {"name": "pyfect", "version": VERSION}


@pytest.mark.parametrize(
    "effect",
    [fx.void, fx.fail_cause(cause.empty)],
    ids=["success", "failure without errors"],
)
def test_leaves_status_unset(effect: fx.Effect[None, Any]) -> None:
    """leaves $name status Unset"""
    seen, tracing = _capture()

    @fx.gen
    def program():
        yield from effect.with_span("test").exit()
        yield from _flush()

    fx.run_sync(program.pipe(layer.provide(tracing)))
    assert _scope_spans(seen)[0]["spans"][0]["status"] == {"code": 0}


def test_pads_64_bit_trace_ids_in_spans_and_links() -> None:
    """pads 64-bit trace ids in spans and links"""
    seen, tracing = _capture()
    parent = ExternalSpan(trace_id="463ac35c9f6413ad", span_id="0020000000000001")

    @fx.gen
    def program():
        yield from fx.void.with_span("test", parent=parent, links=[SpanLink(parent, {})])
        yield from _flush()

    fx.run_sync(program.pipe(layer.provide(tracing)))
    span = _scope_spans(seen)[0]["spans"][0]
    assert span["traceId"] == "0000000000000000463ac35c9f6413ad"
    assert span["links"][0]["traceId"] == "0000000000000000463ac35c9f6413ad"


def _otlp_tracer_layer(serialization: Layer[OtlpSerialization]) -> Layer[otlp_exporter.Flusher]:
    _, http = collector()
    return (
        otlp_tracer.layer(
            url="http://localhost:4318/v1/traces", resource={"service_name": "test-service"}
        )
        .pipe(layer.provide(serialization))
        .pipe(layer.provide(client_layer(http)))
    )


def test_generates_otlp_span_identifiers() -> None:
    """generates OTLP span identifiers"""

    @fx.gen
    def program():
        root = yield from fx.current_span().with_span("root")
        child = yield from fx.current_span().with_span("child", parent=root)
        return root, child

    root, child = fx.run_sync(
        program.pipe(layer.provide(_otlp_tracer_layer(otlp_serialization.layer_json))).or_die()
    )
    assert not isinstance(root, NativeSpan)
    assert not isinstance(child, NativeSpan)
    assert re.fullmatch(r"[0-9a-f]{32}", root.trace_id)
    assert re.fullmatch(r"[0-9a-f]{16}", root.span_id)
    assert child.trace_id == root.trace_id
    assert re.fullmatch(r"[0-9a-f]{16}", child.span_id)


def test_should_preserve_nested_span_context_with_otlp_tracer() -> None:
    """should preserve nested span context with OtlpTracer"""
    inner = fx.succeed(42).with_span("child-span", attributes={"test": "child"})
    program = inner.with_span("parent-span", attributes={"test": "parent"})
    result = fx.run_sync(
        program.pipe(layer.provide(_otlp_tracer_layer(otlp_serialization.layer_json)))
    )
    assert result == 42


def _export_span(ended: fx.Exit[Any, Any], after_end: Any = None) -> OtlpSpan:
    exported: list[TraceData] = []

    def traces(data: TraceData) -> http_body.HttpBody:
        exported.append(data)
        return http_body.EMPTY

    serialization = layer.succeed(
        OtlpSerialization,
        OtlpSerializationService(
            traces=traces, metrics=lambda _: http_body.EMPTY, logs=lambda _: http_body.EMPTY
        ),
    )

    @fx.gen
    def program():
        span: Span = yield from fx.make_span("test")
        assert isinstance(span.status, Started)
        span.end(span.status.start_time + 1, ended)
        if after_end is not None:
            after_end(span)

    fx.run_sync(program.pipe(layer.provide(_otlp_tracer_layer(serialization))))
    spans = [
        span
        for data in exported
        for resource in data["resourceSpans"]
        for scope in resource["scopeSpans"]
        for span in scope["spans"]
    ]
    assert len(spans) == 1
    return spans[0]


def test_leaves_an_empty_cause_unset_without_a_description() -> None:
    """OtlpTracer span status leaves an empty cause Unset without a description"""
    span = _export_span(exit.fail_cause(cause.empty))
    assert span["status"] == {"code": 0}
    assert span["events"] == []
    assert span["attributes"] == []


def test_leaves_interruption_unset_with_effect_fiber_interrupted() -> None:
    """OtlpTracer span status leaves interruption Unset with effect.fiber.interrupted"""
    span = _export_span(exit.interrupt())
    assert span["status"] == {"code": 0}
    assert span["events"] == []
    assert span["attributes"] == [{"key": "effect.fiber.interrupted", "value": {"boolValue": True}}]


def test_exports_a_span_once_when_end_is_called_again() -> None:
    """OtlpTracer span status exports a span once when end is called again"""

    def end_again(span: Span) -> None:
        status = span.status
        assert not isinstance(status, Started)
        span.end(status.start_time + 2, exit.fail("late"))

    span = _export_span(exit.void, end_again)
    assert span["status"] == {"code": 0}


def _exported_names(seen: Collector) -> list[str]:
    return [span["name"] for scope in _scope_spans(seen) for span in scope["spans"]]


def _emit_spans() -> fx.Effect[None, Any, Any]:
    """Ends a root span with a local child, a span continued from a sampled remote parent, and
    a span forced to be sampled under an unsampled remote parent."""
    parent = ExternalSpan(trace_id="0af7651916cd43dd8448eb211c80319c", span_id="b7ad6b7169203331")
    unsampled = ExternalSpan(trace_id=parent.trace_id, span_id=parent.span_id, sampled=False)

    @fx.gen
    def program():
        yield from fx.void.with_span("local").with_span("root")
        yield from fx.void.with_span("remote", parent=parent)
        yield from fx.void.with_span("forced", parent=unsampled, sampled=True)
        yield from _flush()

    return program


def test_sampler_samples_by_the_last_56_bits_of_the_trace_id() -> None:
    """sampler / samples by the last 56 bits of the trace ID"""
    seen, tracing = _capture(otlp_tracer.Sampler(0.5, parent_based=False))

    @fx.gen
    def program():
        for name, trace_id in [
            ("below", "ffffffffffffffffff7fffffffffffff"),
            ("at", "00000000000000000080000000000000"),
        ]:
            parent = ExternalSpan(trace_id=trace_id, span_id="0000000000000001")
            yield from fx.void.with_span(name, parent=parent)
        yield from _flush()

    fx.run_sync(program.pipe(layer.provide(tracing)))
    assert _exported_names(seen) == ["at"]


@pytest.mark.parametrize(("ratio", "expected"), [(0.5, ["span"]), (0, [])])
def test_sampler_keeps_trace_ids_that_are_not_hex_unless_the_ratio_is_0(
    ratio: float, expected: list[str]
) -> None:
    """sampler / keeps trace IDs that are not hex unless the ratio is 0"""
    parent = ExternalSpan(trace_id="trace-456", span_id="0000000000000001")
    seen, tracing = _capture(otlp_tracer.Sampler(ratio, parent_based=False))

    @fx.gen
    def program():
        yield from fx.void.with_span("span", parent=parent)
        yield from _flush()

    fx.run_sync(program.pipe(layer.provide(tracing)))
    assert _exported_names(seen) == expected


def test_sampler_keeps_the_parents_decision_by_default() -> None:
    """sampler / keeps the parent's decision by default"""
    seen, tracing = _capture(otlp_tracer.Sampler(0))
    fx.run_sync(_emit_spans().pipe(layer.provide(tracing)))
    assert _exported_names(seen) == ["remote"]


def test_without_a_sampler_every_sampled_span_is_exported() -> None:
    seen, tracing = _capture()
    fx.run_sync(_emit_spans().pipe(layer.provide(tracing)))
    assert _exported_names(seen) == ["local", "root", "remote", "forced"]


@pytest.mark.parametrize(
    ("trace_id", "kept"),
    [
        # 13 hex digits before the last one; ``int`` would also read these, JavaScript does not
        ("0000000000000000001_000000000000", True),
        ("000000000000000000 0000000000000", True),
        ("0000000000000000000000000000000f", False),
    ],
)
def test_a_sampler_reads_only_hex_digits(trace_id: str, kept: bool) -> None:
    assert otlp_tracer.Sampler(0.5, parent_based=False).keeps(trace_id, None) is kept


def _capture_from_env(env: dict[str, str]) -> tuple[Collector, Layer[otlp_exporter.Flusher]]:
    """``layer_from_config`` with ``env`` added to an endpoint that exports traces."""
    seen, http = collector()
    variables = {
        "OTEL_SERVICE_NAME": "test",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://localhost:4318/v1/traces",
        "OTEL_TRACES_EXPORTER": "otlp",
        "OTEL_BSP_SCHEDULE_DELAY": "3600000",
        **env,
    }
    built = (
        otlp_tracer.layer_from_config()
        .pipe(layer.provide(otlp_serialization.layer_json))
        .pipe(layer.provide(client_layer(http)))
        .pipe(layer.provide(config_provider.layer(config_provider.from_env(variables))))
    )
    return seen, built


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, ["local", "root", "remote", "forced"]),
        ({"OTEL_TRACES_SAMPLER": "parentbased_always_on"}, ["local", "root", "remote"]),
        ({"OTEL_TRACES_SAMPLER": "always_off"}, []),
        ({"OTEL_TRACES_SAMPLER": "traceidratio", "OTEL_TRACES_SAMPLER_ARG": "0"}, []),
        ({"OTEL_TRACES_SAMPLER": "parentbased_always_off"}, ["remote"]),
        (
            {"OTEL_TRACES_SAMPLER": "parentbased_traceidratio", "OTEL_TRACES_SAMPLER_ARG": "0"},
            ["remote"],
        ),
    ],
)
def test_sampler_follows_otel_traces_sampler_and_its_arg(
    env: dict[str, str], expected: list[str]
) -> None:
    """sampler / follows OTEL_TRACES_SAMPLER and OTEL_TRACES_SAMPLER_ARG"""
    seen, tracing = _capture_from_env(env)
    fx.run_sync(_emit_spans().pipe(layer.provide(tracing)))
    assert _exported_names(seen) == expected


@pytest.mark.parametrize(
    ("variable", "env"),
    [
        ("OTEL_TRACES_SAMPLER", {"OTEL_TRACES_SAMPLER": "jaeger_remote"}),
        (
            "OTEL_TRACES_SAMPLER_ARG",
            {"OTEL_TRACES_SAMPLER": "traceidratio", "OTEL_TRACES_SAMPLER_ARG": "1.5"},
        ),
    ],
)
def test_sampler_fails_on_an_unsupported_otel_traces_sampler_or_arg(
    variable: str, env: dict[str, str]
) -> None:
    """sampler / fails on an unsupported OTEL_TRACES_SAMPLER or OTEL_TRACES_SAMPLER_ARG"""
    _, tracing = _capture_from_env(env)
    failed = fx.run_sync_exit(fx.void.pipe(layer.provide(tracing)))
    assert isinstance(failed, fx.Failure)
    assert f'at ["{variable}"]' in failed.cause.pretty()
