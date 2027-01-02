- `cluster_cron`: a run that fails is logged as a warning and the next one is scheduled
  ([Effect-TS/effect#10972](https://github.com/Effect-TS/effect/pull/10972)). The same instant was
  run again until it succeeded, so one that always failed kept the job from ever moving on. Use
  `retry` inside `execute` for a job that must succeed. Each run now has its own scope: its
  finalizers run and its child fibers end before the next run is scheduled.
