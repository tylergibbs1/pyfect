- A child workflow started with `execute(payload, discard=True)` beside a durable wait is
  dispatched before its parent suspends. The suspension could interrupt it first, so it started
  only on the parent's next replay (Effect #10844).
