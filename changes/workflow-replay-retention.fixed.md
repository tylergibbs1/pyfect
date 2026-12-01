- A workflow that suspends many times on a cluster no longer keeps a `WorkflowInstance` for every
  earlier run until it finishes. In memory and on a cluster, an earlier run's instance that a
  finalizer still holds no longer keeps its deferred waits (part of Effect #10913).
