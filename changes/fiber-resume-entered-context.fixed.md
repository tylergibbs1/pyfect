- A fiber resumed from code running inside the `contextvars.Context` it parked in (which
  `Context.run` refuses to enter twice) now resumes in a copy of that context, with the same
  values, instead of raising `RuntimeError` into the waker and staying suspended forever
  ([Effect-TS/effect#11013](https://github.com/Effect-TS/effect/pull/11013)).
