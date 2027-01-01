- `http.trace_context.to_headers` names the nearest ancestor that propagates for a span with
  `DisablePropagation`, so the receiver's spans join that trace. The headers had the ids `noop`, which
  receivers ignore; a span without such an ancestor still gives those
  ([Effect-TS/effect#12215](https://github.com/Effect-TS/effect/pull/12215)).
