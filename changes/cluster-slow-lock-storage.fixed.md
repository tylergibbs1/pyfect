- `cluster`: runners keep their shards when the database is slow. On PostgreSQL and MySQL, the
  shard-lock statements of a busy runner queued on its one lock connection, those at the back passed
  their deadline while they waited, and the runner replaced the connection, which gave up locks it
  still held. The statements now take turns, and each has its deadline from the start of its own
  turn. The check of a shard's lock before a persisted reply is stored no longer writes the runner's
  heartbeat, and checks that wait together share one query. After a failed lock statement, a runner
  counts lock storage as recovered once its lock connection answers; it asked on another connection,
  so a runner without shards could go on using a lost lock connection and never take any. And shards
  locked just as lock storage fails are released together, not one by one
  (Effect-TS/effect#11756).
