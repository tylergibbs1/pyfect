- `ai.openai_compat`: usage reports prompt cache writes (`cache_write_tokens`,
  `cache_creation_tokens` or `cached_creation_tokens`) as `input_tokens.cache_write` and no
  longer counts them as uncached; without them usage is unchanged. A JSON `true` in a usage
  details field is no longer counted as one token
  ([Effect-TS/effect#11178](https://github.com/Effect-TS/effect/pull/11178)).
