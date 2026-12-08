- `ai.transcription_model`: the `TranscriptionModel` service, which transcribes recordings
  (`transcribe`) and live audio streams (`transcribe_live`, with segment updates that become
  final), and `transcribe_live_buffered`, which reconnects a live session on a schedule and
  replays the audio since the last final segment, keeping at most `max_duration` of it
  (`"sliding"` drops the oldest audio and reports it with `AudioDiscarded`; `"error"` fails).
  `ai.openai.transcription_model` puts OpenAI behind it: recordings go to
  `/audio/transcriptions` (`client.Service.create_transcription`, a multipart upload), and with
  `layer_realtime` or `model_realtime` live audio goes to a Realtime transcription session over
  a WebSocket, which commits the tail when the audio ends and fails with a retryable `AiError`
  when transcripts are still due `flush_timeout` later. `ai.openrouter.transcription_model`
  puts OpenRouter's recordings behind it (`client.Service.create_transcription`), sending a URL
  on for the provider to download
  ([Effect-TS/effect#10710](https://github.com/Effect-TS/effect/pull/10710)).
