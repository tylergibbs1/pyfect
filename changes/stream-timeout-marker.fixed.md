- `Stream.timeout` and `timeout_or_else`: a run interrupted while the timed-out source was still
  cleaning up ends with the interruption only. Its cause also held an internal `_TimedOut` defect,
  so it was reported as a crash
  ([Effect-TS/effect#12273](https://github.com/Effect-TS/effect/pull/12273)).
