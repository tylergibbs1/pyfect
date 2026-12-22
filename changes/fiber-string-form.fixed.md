- `format_logfmt`, `format_simple` and schema messages write a fiber as `Fiber(#1)`, as `repr` and
  the JSON loggers do, and any other object whose attributes they cannot see (one with `__slots__`,
  a compiled pattern) by its own `repr`: each was `Fiber({})`, whichever fiber it was
  ([Effect-TS/effect#12015](https://github.com/Effect-TS/effect/pull/12015)).
