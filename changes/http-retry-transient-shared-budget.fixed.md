- `http.client`: `retry_transient` no longer makes more retries than `times` or its schedule allow
  when a call sees both transient responses and transient errors. Each had a budget of its own, so
  `times=2` could send a request 9 times; one budget now covers the call, and the last attempt's
  response or error is returned
  ([Effect-TS/effect#11999](https://github.com/Effect-TS/effect/pull/11999)).
