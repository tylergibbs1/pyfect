- `ai.transcription_model`: the `TranscriptionModel` service, which transcribes recordings
  (`transcribe`) and live audio streams (`transcribe_live`, with segment updates that become
  final), and `transcribe_live_buffered`, which reconnects a live session on a schedule and
  replays the audio since the last final segment, keeping at most `max_duration` of it
  (`"sliding"` drops the oldest audio and reports it with `AudioDiscarded`; `"error"` fails)
  ([Effect-TS/effect#10710](https://github.com/Effect-TS/effect/pull/10710)).
