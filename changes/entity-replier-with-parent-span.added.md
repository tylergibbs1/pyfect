- `Replier.with_parent_span(request)` runs a queue entity's mailbox work under the request's
  parent span, usually its RPC server span (`.pipe(replier.with_parent_span(request))`); it
  leaves the effect unchanged when the RPC is not traced
  ([Effect-TS/effect#11384](https://github.com/Effect-TS/effect/pull/11384)).
