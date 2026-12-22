- `Duration.divide` and `divide_unsafe` divide a duration with nanosecond precision by a fraction,
  rounded to the nearest nanosecond: `nanos(3).divide(1.5)` was `None` and `divide_unsafe` gave
  `zero`, though the same length in whole milliseconds divided
  ([Effect-TS/effect#11601](https://github.com/Effect-TS/effect/pull/11601)).
