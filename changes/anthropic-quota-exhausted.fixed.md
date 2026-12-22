- `ai.anthropic`: a 402 billing error is a `QuotaExhaustedError`, not an `UnknownError`, and an
  error's metadata has Anthropic's `error.details.error_code` as `errorCode`. A 429 for a reached
  monthly spend limit looked like any rate limit: it is still a `RateLimitError`, as a program may
  handle it as one, and has `metadata["anthropic"]["errorCode"] == "enforced_spend_limit_reached"`
  ([Effect-TS/effect#11800](https://github.com/Effect-TS/effect/pull/11800)).
