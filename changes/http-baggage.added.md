- W3C baggage, opt-in as in Effect 4.2's `HttpTraceContext`
  ([Effect-TS/effect#11301](https://github.com/Effect-TS/effect/pull/11301)):
  `trace_context.baggage_from_header` and `baggage_to_header`, `trace_context.CurrentBaggage`,
  `middleware.baggage`, which sets it from a request's `baggage` header, and
  `HttpClientService.with_baggage`, which forwards it. `follow_redirects` now also drops a
  `baggage` header on a hop to another origin, as it drops credentials.
