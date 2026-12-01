- The observability guide says what an OTLP exporter drops when an export fails and during the
  60-second pause that can follow. The guide and the `otlp_exporter.make` docstring say that the
  pause ends after the 60 seconds, with no push or export needed. The platform guide says that
  `offset` in `fs.stream` doesn't skip any bytes on a FIFO.
