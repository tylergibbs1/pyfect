- `PgPoolConfig.connect_retry_schedule` retries a checkout whose connect failed while the error
  is retryable (a socket error, `connect_timeout`, SQLSTATE class `08`; never authentication),
  within `acquire_timeout`, as Effect 4.2's `connectRetrySchedule`
  ([7b42d45](https://github.com/Effect-TS/effect/commit/7b42d454e6880e3ed1756c1d54836ccef85b1b8d)).
