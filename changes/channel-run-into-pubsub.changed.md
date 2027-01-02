- `Channel.run_into_pubsub` and `run_into_pubsub_array` stop pulling once their `PubSub` is ended or
  shut down, running the channel's finalizers, and succeed with `None`, as the `Stream` methods do
  ([Effect-TS/effect#12374](https://github.com/Effect-TS/effect/pull/12374),
  [Effect-TS/effect#12432](https://github.com/Effect-TS/effect/pull/12432)). Before, they ran the
  channel to its end and succeeded with its end value. To get that value, publish from the channel
  itself: `source.run_for_each(pubsub.publish)`.
