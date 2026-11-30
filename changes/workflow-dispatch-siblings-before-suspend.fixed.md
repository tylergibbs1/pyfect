- A workflow's durable wait lets its concurrent siblings dispatch their child workflows before the
  run suspends, also siblings that start after the wait does. And a durable wait that loses a
  race while a sibling activity runs can be interrupted while it waits for that activity (Effect
  #10847).
