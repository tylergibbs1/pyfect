- OpenAI: a `Chat` can go on after `generate_text` makes an image. The image's result wasn't
  marked `provider_executed`, so the next request failed with "Cannot replay provider-executed
  tool item" or sent it as a local function's output (Effect #10894).
