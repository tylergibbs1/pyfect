- `RpcSerializationService.make_unsafe(on_decode_error=...)` also hands over
  `MaxBufferSizeExceeded`, for a line over the limit, and reads on at the next line; `decode` raised
  it. Annotate the handler's parameter `NdjsonDecodeError | MaxBufferSizeExceeded`, and check for the
  second where you caught it. Without a handler `decode` still raises, and then passes over the rest
  of that line instead of reading it as a new one.
