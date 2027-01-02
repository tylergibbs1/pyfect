- OTLP exporters send at most 4 batches at a time and hold at most 2048 more logs or spans, or one
  batch if `max_batch_size` is larger
  ([Effect-TS/effect#10887](https://github.com/Effect-TS/effect/pull/10887)). Neither had a limit,
  so a slow collector could take up any amount of memory. What does not fit is dropped.
  `concurrency` (a number or `"unbounded"`), `max_queue_size` and `on_drop`, called with the number
  dropped, set this on `otlp.layer*`, `otlp_logger` and `otlp_tracer`; `layer_from_config` reads the
  queue sizes from `OTEL_BLRP_MAX_QUEUE_SIZE` and `OTEL_BSP_MAX_QUEUE_SIZE`.
