- `ai.openrouter.decision_model`: when OpenRouter refuses one question, `decide_settled` reports it
  as `"Refused"` and keeps the others' answers, and `decide` fails with a `ContentPolicyError`
  naming it. One refusal failed the whole request with `InvalidResponseError`, as the client's
  `create_decisions` still does: its answer types have no refusal before the next minor release
  ([Effect-TS/effect#11966](https://github.com/Effect-TS/effect/pull/11966)).
