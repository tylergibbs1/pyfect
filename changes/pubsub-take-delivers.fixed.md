- `PubSub` and `Queue`: a take that makes room for a waiting `publish` or `offer` delivers what it took
  even if the fiber it lets go on interrupts the taker at once; what it took was lost. A
  `PubSub` `take_between` that had to wait also takes the other messages there are by then, up to its
  maximum, where it returned as soon as it had its minimum
  ([Effect-TS/effect#12344](https://github.com/Effect-TS/effect/pull/12344)).
