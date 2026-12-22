- `cluster`: an interrupted request of an RPC annotated both `WithTransaction` and `Uninterruptible`
  runs again, as one without a transaction does. It was sent to its entity again while its first
  run was still rolling back, when the entity drops it, so it was never answered.
