- `Stream.run_into_pubsub`, `to_pubsub` and `to_pubsub_take`, and the sinks `sink.from_queue` and
  `sink.from_pubsub`, stop reading once their pubsub or queue is ended or shut down. They went on
  pulling the stream and threw its items away, for good if it never ended, and its finalizers did
  not run. And `shutdown_on_end` no longer shuts down a pubsub that was ended: its subscribers
  lost the messages they had yet to take, and the last one
  ([Effect-TS/effect#12374](https://github.com/Effect-TS/effect/pull/12374)).
