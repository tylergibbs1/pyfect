- `otel.tracer`: a fiber step under a span reuses the OpenTelemetry context the span's last step
  ran in while the active context stays the same, instead of building a new one each step
  ([Effect-TS/effect#11305](https://github.com/Effect-TS/effect/pull/11305)).
