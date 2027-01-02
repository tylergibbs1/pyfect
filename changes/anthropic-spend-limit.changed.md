- `ai.anthropic`: a 429 for an organization's spend limit (`enforced_spend_limit_reached`) is a
  `QuotaExhaustedError`, which is not retried
  ([Effect-TS/effect#11800](https://github.com/Effect-TS/effect/pull/11800)). It was a
  `RateLimitError`. A handler that falls back to another model on `RateLimitError` should catch
  both.
