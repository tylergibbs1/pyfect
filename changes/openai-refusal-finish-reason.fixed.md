- `ai.openai`: a response in which the model refuses finishes with `content-filter`, as with the other
  providers; it finished with `stop`, like an answer. One that also calls tools still finishes with
  `tool-calls`, and its handlers run
  ([Effect-TS/effect#11880](https://github.com/Effect-TS/effect/pull/11880)).
