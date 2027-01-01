- `Semaphore`: a small request no longer waits for good while enough permits are free. When a larger
  request paused just as the permits it waited for came back, and `take_if_available` or
  `with_permits_if_available` took some of them in the meantime, a smaller request behind it was
  not woken until the next release
  ([Effect-TS/effect#12089](https://github.com/Effect-TS/effect/pull/12089)).
