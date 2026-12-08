- `testing.TestClock.state_unsafe()` returns a `testing.TestClockState`: the clock's time and
  its pending sleeps, soonest first, each deadline with the `Latch` the sleeping fiber waits
  on (what its `Supervisor` sees it blocked on), as Effect 4.2's `TestClock.stateUnsafe`.
