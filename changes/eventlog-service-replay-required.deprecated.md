- `eventlog.event_log.EventLogService`: building it without `replay=` is deprecated and warns
  (pyright reports the call through a deprecated overload); `replay` becomes required in 0.8.0.
  Until then such a service's `replay()` dies with `NotImplementedError`.
