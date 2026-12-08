- `otlp_tracer.Sampler(ratio, parent_based=True)`, passed as `otlp_tracer.make` / `layer`'s
  `sampler` or `otlp.layer`'s `tracer_sampler`: keeps the share `ratio` of traces, decided from
  the trace ID so a trace's spans agree; with `parent_based`, a span with a parent follows the
  parent's `sampled` flag. It only drops spans, and without one every sampled span is exported,
  as before. `layer_from_config` doesn't read `OTEL_TRACES_SAMPLER` yet (0.8.0) (Effect 4.2's
  [f6075de](https://github.com/Effect-TS/effect/commit/f6075de491fe8247328c86979cab766b974ed835)).
