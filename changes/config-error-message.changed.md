- `ConfigError.message` describes the cause the error was made with, and stays when `cause` is
  replaced, also in copies and pickles ([Effect-TS/effect#10939](https://github.com/Effect-TS/effect/pull/10939)).
  It followed the current `cause`. A subclass that wraps the cause should pass the wrapped one to
  `super().__init__`, or define its own `message` property.
