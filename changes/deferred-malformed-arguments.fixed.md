- `ai`: with `tool_call_validation="deferred"`, a tool call whose arguments are not valid JSON is
  returned with their text as its `params`, and the response goes on. One such call failed the whole
  response with OpenAI, OpenAI-compatible servers, Anthropic and Bedrock, and OpenRouter's streams
  gave its arguments as `{}`. When such a call is sent back to the model, its text goes as
  `{"INVALID_JSON": "..."}`, since providers only take an object. Without deferred validation the
  response fails as before
  ([Effect-TS/effect#12153](https://github.com/Effect-TS/effect/pull/12153)).
