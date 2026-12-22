- `cluster`: cancelling a persisted request works while another runner in the same process shuts
  down. An entity or singleton that interrupted a persisted request it had made did not cancel it
  if another `Sharding` instance in the process was tearing down the same entity type, entity or
  shard: no interrupt was stored, and the request ran on. Each instance now tracks its own
  teardowns (Effect-TS/effect#11968).
