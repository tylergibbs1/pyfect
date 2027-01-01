- A span made with an explicit `parent` that disables propagation (`DisablePropagation`, or a
  span made with tracing off) attaches to that parent's nearest propagating ancestor, or starts
  a trace of its own if there is none. It was left unsampled, so no exporter saw it, or joined
  the trace of an external parent it should have skipped
  ([Effect-TS/effect#12222](https://github.com/Effect-TS/effect/pull/12222)).
