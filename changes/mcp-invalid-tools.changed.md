- `ai.mcp_server`: registering a toolkit dies when a tool's annotations are invalid, such as a
  `tool.Title` that is not a string
  ([Effect-TS/effect#10982](https://github.com/Effect-TS/effect/pull/10982)). The tool was listed
  with it, and a client could refuse the whole list. Give the annotation a value of its type.
