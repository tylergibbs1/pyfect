- `otlp_exporter.Flusher.flush` also waits for the exports already under way, and interrupting it no
  longer cancels one. It returned while they were still unfinished. Give the flush a timeout to
  bound the wait. An exporter logs that it was disabled to the loggers of the program that made it,
  not to those of the fiber that flushed it, and closing its scope takes `shutdown_timeout` at most,
  even with an HTTP client that cannot be interrupted.
