- Anthropic: a `text/plain` file given as a base64 `data:` URL is decoded. Its URL was sent as
  the document's text. One that isn't valid base64 fails with `InvalidUserInputError` before any
  request. Text bytes that aren't valid UTF-8 get U+FFFD where they raised
  `UnicodeDecodeError`, and a leading byte-order mark is dropped (Effect #10896).
