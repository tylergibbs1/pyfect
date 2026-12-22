- `ai.amazon_bedrock`: dynamic tools, such as those of `mcp_client.toolkit`, are sent to the model
  with their JSON Schema. Any toolkit with one failed with `InvalidUserInputError` before a request
  was made ([Effect-TS/effect#11981](https://github.com/Effect-TS/effect/pull/11981)).
