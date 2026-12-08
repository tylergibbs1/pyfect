- `chat.slack`: `SlackChatService.find_posts(thread, stamp, after=)` returns the app's own
  messages in a thread or channel whose metadata equals `stamp`, oldest first, from one history
  request with no retry, to find a post after an `uncertain` failure; `slack_chat.metadata(message)`
  reads a message's metadata back, and `fetch_message` and `history` now ask Slack for
  `include_all_metadata` ([Effect-TS/effect#11622](https://github.com/Effect-TS/effect/pull/11622)).
