- Cluster message storage on PostgreSQL ends the transactions of a runner that has not answered for
  `shard_lock_expiration` (35 seconds by default), so a frozen runner no longer keeps its row locks
  ([Effect-TS/effect#12689](https://github.com/Effect-TS/effect/pull/12689)). A `WithTransaction`
  handler may wait for longer than that, but one that blocks the runner's thread for longer loses
  its transaction, and its request runs again: move blocking work to a thread. The storage sets
  `idle_in_transaction_session_timeout` in the transactions it begins, in place of the server's
  setting. Nothing stored changes, and runners on 0.7 can share the database.
