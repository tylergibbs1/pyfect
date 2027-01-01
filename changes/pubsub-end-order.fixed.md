- `PubSub.end`: every message published before the end is delivered before the final one, also when
  several takes wait on one subscription. A take that was waiting could get the final message while
  another one's messages were still being handed out, and the message it should have had went to a
  later take
  ([Effect-TS/effect#12336](https://github.com/Effect-TS/effect/pull/12336)).
