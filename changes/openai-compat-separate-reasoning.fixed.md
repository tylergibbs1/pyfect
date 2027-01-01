- `ai.openai_compat`: output tokens are counted right for a provider that reports reasoning tokens
  apart from completion tokens, as xAI does. For 9 tokens of text after 94 of reasoning, the usage
  said 9 in all and -85 of text; it now says 103 and 9, and so does the span's
  `gen_ai.usage.output_tokens`. A program that adds the reasoning tokens to the total itself counts
  them twice now ([Effect-TS/effect#12272](https://github.com/Effect-TS/effect/pull/12272)).
