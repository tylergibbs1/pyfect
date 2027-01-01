- `observability`: the OTLP exporters read at most 64 KiB of a collector's response. A response that
  never ended kept the export waiting, and with it `Flusher.flush` and every later export on the
  interval. A batch also counts as delivered once the collector accepts it, before the response's
  body is read, so a flush that times out during that read no longer has delta metrics sent twice
  ([Effect-TS/effect#12144](https://github.com/Effect-TS/effect/pull/12144)).
