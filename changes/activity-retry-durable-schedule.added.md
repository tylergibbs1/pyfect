- `workflow.activity.retry(schedule=..., name=...)` retries on a durable schedule: it waits with
  `durable_clock.sleep`, so a long wait suspends the workflow, and a replay steps the schedule at
  the recorded attempt times with seeded randomness (the same draws as Effect). `name` defaults
  to the activity's name, so only an activity may go without one; a failure holding a defect is
  not retried, as in `Effect.retry`
  ([Effect-TS/effect#11265](https://github.com/Effect-TS/effect/pull/11265)).
