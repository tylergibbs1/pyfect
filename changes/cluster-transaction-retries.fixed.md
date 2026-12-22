- `cluster`: a persisted `WithTransaction` request whose handler dies of a deadlock, a serialization
  failure or a lost connection runs again after a backoff, on an entity with
  `disable_fatal_defects=True`. The defect was saved as the request's reply for good, though its
  transaction had rolled back and a second try would have worked (Effect-TS/effect#11691).
