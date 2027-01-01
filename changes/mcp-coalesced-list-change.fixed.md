- `McpServer`: a tool call that changes the list of tools, prompts or resources while another such
  change is waiting to go out now waits for the notification too. Over HTTP its response could come
  first, as plain JSON, and that client never heard of the change
  ([Effect-TS/effect#12165](https://github.com/Effect-TS/effect/pull/12165)).
