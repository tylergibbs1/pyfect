- `client.retry_after_at_most(max_delay)`, a `Schedule.while_` predicate that makes
  `retry_transient` give up instead of sleeping when a `Retry-After` asks for longer than
  `max_delay` ([Effect-TS/effect#11120](https://github.com/Effect-TS/effect/pull/11120)).
