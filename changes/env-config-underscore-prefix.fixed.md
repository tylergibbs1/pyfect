- Config from the environment: a struct, record or array under a name that holds a `_` now finds its
  variables, such as `config.schema(S.Struct(App), "MY_APP")` with `MY_APP_HOST` set. It found none,
  so the config counted as absent and `with_default` used its default without a word. As under a name
  without `_`, a struct with only some of its required variables set now fails and names the missing
  one ([Effect-TS/effect#12203](https://github.com/Effect-TS/effect/pull/12203)).
