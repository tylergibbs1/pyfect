- `Pool`: closing the pool's scope waits for items that are being released at that moment, after
  `invalidate` or an expired time to live, before it closes what they depend on. An item that expired
  just as the pool closed is released, where it could be left open. When the release of an item dies,
  and the logger that reports it dies too, the pool still releases its other items and its close
  still ends
  ([Effect-TS/effect#12346](https://github.com/Effect-TS/effect/pull/12346)).
