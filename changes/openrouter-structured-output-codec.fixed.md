- `ai.openrouter`: `generate_object` decodes the response with the schema it was asked for. Models
  other than OpenAI's were sent their own family's schema but read with OpenAI's, so a correct
  answer failed with `StructuredOutputError` for tuples (Gemini) and `UnsupportedSchemaError` for
  unions at the root (Claude)
  ([Effect-TS/effect#11973](https://github.com/Effect-TS/effect/pull/11973)).
