- OpenRouter: a streamed response's finish metadata has `provider`, the provider that served it
  (from Effect #10907). Decoding dropped the key, so it was missing even when the last chunk
  had it. It is now the latest string any chunk gave. Chunks from
  `create_chat_completion_stream` also include `provider` when it is a string.
