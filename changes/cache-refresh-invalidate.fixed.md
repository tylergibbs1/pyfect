- `Cache`: a `refresh` still running when its key is invalidated (`invalidate`, `invalidate_when` or
  `invalidate_all`) no longer changes the cache when it ends. It put the value from before the
  invalidation back, over one cached since, or removed that one when its own time to live was zero.
  Whoever called `refresh` still gets its outcome
  ([Effect-TS/effect@9b297cb](https://github.com/Effect-TS/effect/commit/9b297cbf8c6b44aed9bf8c3f3a6fab8ec6340735)).
