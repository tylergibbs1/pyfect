- `Stream.throttle(strategy="enforce")` refills its bucket by monotonic time when the period is
  positive, so moving the wall clock back no longer admits chunks early
  ([Effect-TS/effect#11600](https://github.com/Effect-TS/effect/pull/11600)).
