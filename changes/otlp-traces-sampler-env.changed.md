- `otlp.layer_from_config` and `otlp_tracer.layer_from_config` follow `OTEL_TRACES_SAMPLER` and
  `OTEL_TRACES_SAMPLER_ARG`
  ([Effect-TS/effect#10108](https://github.com/Effect-TS/effect/pull/10108)). They ignored both, so
  a deployment that sets them for its other services exported every trace. Unset them to go on doing
  so. An unsupported sampler, or a ratio outside 0 to 1, is a defect as the layer is built.
