- `PoolStats.acquiring` counts acquisitions that have started but not exited, pre-warming and
  replacements included, whether or not a borrower waits on them; `PgPool.stats` and
  `PgClient.pool_stats` report it too. It defaults to `0`, so a `PoolStats` built by hand
  still works. `PoolItem.release(exit)` returns one lease of the item when the effect runs
  ([Effect-TS/effect@4fcd9ac](https://github.com/Effect-TS/effect/commit/4fcd9ac2b4772179de11afde92064fc43adbc8e6)).
