- `Stream.throttle` and `throttle_effect` with `strategy="enforce"` let every chunk the bucket can
  hold through when the rate has no limit, that is when `duration` is zero or `units` is infinite.
  They dropped the chunks that came while the clock had not moved, often the whole stream
  ([Effect-TS/effect#12274](https://github.com/Effect-TS/effect/pull/12274)).
