- Workflows: the replays of a suspended run use its scope again while nothing is registered on it,
  in memory and on a cluster
  ([Effect-TS/effect#10913](https://github.com/Effect-TS/effect/pull/10913)), so an execution that
  suspends many times no longer keeps an empty scope for every run. A finalizer or a compensation
  registered late through an earlier run's `WorkflowInstance` can now see how the execution ended.
  It saw a success, so a compensation registered that way never ran.
