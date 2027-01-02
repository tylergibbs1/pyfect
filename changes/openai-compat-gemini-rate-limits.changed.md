- `ai.openai_compat`: Gemini's 429 `RESOURCE_EXHAUSTED` is a `RateLimitError`, with its
  `retry_after`, and every 402 is a `QuotaExhaustedError`
  ([Effect-TS/effect#12440](https://github.com/Effect-TS/effect/pull/12440)). They were a
  `QuotaExhaustedError`, which is not retried, and an `UnknownError`. A handler of either should
  catch the new reason.
