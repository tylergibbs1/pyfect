- `RcRef` and `Pool`: closing the scope that owns one from its own `acquire` no longer hangs. The
  close waited for the acquisition to end, and the acquisition for the close. The acquisition is
  now interrupted once the scope is closed, and what it had acquired is released
  ([Effect-TS/effect#12088](https://github.com/Effect-TS/effect/pull/12088)).
