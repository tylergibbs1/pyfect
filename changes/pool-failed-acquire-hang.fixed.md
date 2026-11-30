- `Pool.get` and `Pool.use` no longer sometimes hang after a failed acquisition: a borrower
  that was about to wait when its acquisition failed now gets that failure, and one that
  arrives while the pool is growing is always counted (Effect #10988).
