- `otel.tracer`: a span made with `sampled=False` is not recorded or exported, whatever the
  SDK's sampler decides; it carries a valid trace context (the parent's trace and trace state,
  unsampled flags) for propagation. Spans pyfect leaves sampled still go to the SDK's sampler
  ([Effect-TS/effect#11136](https://github.com/Effect-TS/effect/pull/11136)).
