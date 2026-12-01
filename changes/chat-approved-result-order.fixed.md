- `Chat` history has the result of an approved or denied tool call before the answer the model
  gave from it. It came after the answer, apart from its call, so the next request sent the
  provider a call without its result. `prompt.from_response_parts` puts such results in a tool
  message before the assistant message (Effect #10836). A chat saved earlier keeps the old order.
