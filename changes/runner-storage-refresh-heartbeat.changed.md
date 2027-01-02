- `cluster.runner_storage`: `refresh` takes `heartbeat=`, and a storage of your own, or a wrapper of
  one, must accept it and pass it on
  ([Effect-TS/effect#11756](https://github.com/Effect-TS/effect/pull/11756)). `False` asks only for
  the locks: the runner checks a shard's lock that way before it stores a persisted reply. Add
  `*, heartbeat: bool` to the `refresh` you give `RunnerStorageService` or define on an
  `EncodedRunnerStorage`; one without it raises `TypeError`. Nothing stored changes.
