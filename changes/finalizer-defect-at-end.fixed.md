- `Channel.catch_cause`, `Stream.catch_cause` and what is built on them (`catch_defect`,
  `tap_cause`, `ignore_cause`) see the defect of a finalizer that dies when the stream ends; they
  took it for a plain end. `async for` over `Stream.to_async_iterable` raises it, where the loop
  ended as if nothing had happened, and a sink's `catch_cause` no longer catches it: it is the
  stream's failure, not the sink's. The handlers of a channel given to `pipe_to_or_fail` no longer
  see upstream's failures in `catch_cause` either, as documented
  ([Effect-TS/effect@c1943c0](https://github.com/Effect-TS/effect/commit/c1943c09d808c3975dcaf71ff93750c345aa5a8a)).
