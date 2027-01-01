- `cluster`: on SQL Server, acknowledging a stream chunk, clearing an entity's messages and
  `message_retention`'s cleanup no longer deadlock with a runner's poll for messages. They changed a
  request's replies before its other messages, and a poll locks messages before it reads their
  replies, so SQL Server could end either one. They now change the messages first
  ([Effect-TS/effect#12232](https://github.com/Effect-TS/effect/pull/12232)).
