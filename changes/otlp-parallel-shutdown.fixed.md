- **An OTLP exporter in a parallel scope waits for its exports when the scope closes.** The
  scope's finalizers ran at once, so closing it interrupted the exports in flight instead of
  waiting up to `shutdown_timeout` for them, and their telemetry was lost. The exporter now
  stops its timer, exports what is left and waits, in that order, in any scope, as since
  Effect-TS/effect#10887. Its finalizers are in a sequential child scope, so the scope's
  `finalizer_count` counts 1 for the exporter instead of 4 (3 with an infinite interval), and a
  custom `Flusher`'s `register` gets that child as its `Scope`. The client, the body's effect
  and loggers still get the scope the exporter was made in.
