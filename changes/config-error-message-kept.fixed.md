- `ConfigError.message` is written when the error is made, so it, `str(error)`, tracebacks and
  log lines still say what went wrong after `cause` is replaced, also in a copied or unpickled
  error. With `cause` set to `None`, `message` was `None` (Effect #10939).
