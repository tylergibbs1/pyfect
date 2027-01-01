- `Stream.changes_with_effect` and `Stream.drop_while_effect` can be interrupted, and let other
  fibers run, while they skip items of a stream that is always ready, such as
  `stream.from_pull(fx.succeed(fx.succeed((1,))))`. They held their thread until an item came
  through, for good if none did, so not even a timeout could stop them. The same goes for
  `Stream.partition` and `partition_queue` with an unbounded capacity, and for `sink.fold` in a
  channel ([Effect-TS/effect#12487](https://github.com/Effect-TS/effect/pull/12487)).
