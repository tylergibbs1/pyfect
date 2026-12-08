- `pyfect.supervisor`, Effect 4.2's `Supervisor`: an object with `on_start`, `on_end`,
  `on_block` and `on_unblock` observes the fibers created where `CurrentSupervisor` provides it,
  and `on_block` receives what a parked fiber waits on (the `Deferred`, `Queue`, `Semaphore`,
  fiber, set of racers, `TxRef`s read, ...). `supervisor.combine` and `supervisor.layer` add
  supervisors, `Effect.with_supervisor` runs an effect in an observed child fiber, and
  `fx.callback` takes `blocked_on`. A hook that raises is reported to `sys.unraisablehook`
  and changes nothing else. `Semaphore.with_permits_traced` traces only the wait for
  permits, in a span made only when the request queues.
