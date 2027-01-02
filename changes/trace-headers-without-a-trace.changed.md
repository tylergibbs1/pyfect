- `http.trace_context.to_headers` gives no headers for a span that propagates nothing: one with
  `DisablePropagation` and no propagating ancestor, or one made with tracing off
  ([Effect-TS/effect#12215](https://github.com/Effect-TS/effect/pull/12215)). It gave `b3` and
  `traceparent` with the ids `noop`, which receivers ignore. Read them with
  `to_headers(span).get("traceparent")`.
