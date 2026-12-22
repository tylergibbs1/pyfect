- `Channel.pipe_to_or_fail` and `Stream.run`, interrupted while the sink cleans up after the
  stream failed, report the stream's own failure (or its defect) beside the interruption, no
  longer the internal defect that carries it past the sink, `Die(Done(Cause(...)))`
  ([Effect-TS/effect#11964](https://github.com/Effect-TS/effect/pull/11964)).
