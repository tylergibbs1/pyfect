- `pyfect.http.middleware.rate_limit` charges each request to a `RateLimiter` key before the
  app runs: a request over the quota skips the app and gets `exceeded_response` (an empty
  429 by default, or an effect that may fail with a declared HttpApi error), and responses
  carry `RateLimit-Limit`, `RateLimit-Remaining`, `RateLimit-Reset` and, when rejected,
  `Retry-After` ([Effect-TS/effect#11287](https://github.com/Effect-TS/effect/pull/11287)).
