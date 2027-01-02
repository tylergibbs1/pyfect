- `chat.slack`: the app's own posts with a custom `author` have `is_self` and the bot user as their
  author in webhook events, `history` and `fetch_message`, and a message's `username` is its
  author's name before the app's
  ([Effect-TS/effect#11554](https://github.com/Effect-TS/effect/pull/11554)). Only `find_posts` and
  `normalize(..., bot_id=...)` knew them. A handler that answers such posts has to stop skipping
  messages that are `is_self`.
