- `pyfect.fiber_diagnostics`: a `Supervisor` that keeps the live fibers it sees and what each
  waits on (`snapshot`, `stats`), the defects of fibers that died with nobody waiting
  (`unjoined_defects`), `settle` to wait until they stop changing, and `watch` to be called
  back when they stall
  ([Effect-TS/effect#11326](https://github.com/Effect-TS/effect/pull/11326)).
