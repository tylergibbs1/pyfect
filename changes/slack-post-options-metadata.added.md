- `chat.slack`: `SlackPostOptions` gains `metadata` (a `SlackMetadata` event type and JSON
  payload, sent as message metadata on `post` and `edit`), `author` (a `SlackAuthor`, sent as
  `username` and `icon_url` on `post` and a native stream's start) and `blocks` (Block Kit
  blocks after the adapter's own on `post` and `edit`). More than 50 blocks fail `TooLarge`
  (`msg_blocks_too_many`) before the call, Slack's `metadata_too_large` is `TooLarge`, and
  `chat_markdown.stream` posts and edits instead of streaming natively while `metadata` or
  non-empty `blocks` are set. `SlackChatService.bot_id` reads the app's `bot_id` from
  `auth.test`, and `slack_chat.normalize(..., bot_id=)` makes a message with that `bot_id` and
  no `user` the bot's own (`is_self`, its author the bot user)
  ([Effect-TS/effect#11554](https://github.com/Effect-TS/effect/pull/11554)).
