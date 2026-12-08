- `HttpClientService.with_rate_limiter(fails_with="HttpClientError")` reports a failure of the
  limiter (its store unreachable) as an `HttpClientError` whose `TransportError` carries the
  request and the limiter's error as its cause, so `retry_transient` and circuit breakers
  treat it as a transport failure. Left out, limiter failures stay `RateLimiterError`
  ([Effect-TS/effect@d055e9f](https://github.com/Effect-TS/effect/commit/d055e9f)).
