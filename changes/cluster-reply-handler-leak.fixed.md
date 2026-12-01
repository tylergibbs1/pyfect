- Cluster `MessageStorage.register_reply_handler`: a request whose last waiter was interrupted no
  longer leaves an empty entry behind, which grew memory by one entry per such request (Effect
  #10812).
