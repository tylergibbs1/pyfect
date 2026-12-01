- After a `ConfigError`'s `cause` is set to `None`, or to anything that isn't a `SourceError` or
  `SchemaError`, `message`, `str(error)`, tracebacks and log lines still say what went wrong,
  also in a copied or unpickled error. `message` was `None` (part of Effect #10939).
