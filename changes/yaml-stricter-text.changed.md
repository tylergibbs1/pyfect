- `yaml.parse` and `yaml.parse_all` refuse text that YAML does not allow, where they guessed a value
  ([Effect-TS/effect#12414](https://github.com/Effect-TS/effect/pull/12414)): unquoted text that
  starts with `@`, `` ` ``, `%`, `>`, `|`, `,`, `]` or `}`, an empty entry in `[a, , b]`, text after
  a quoted key, an anchor, tag or alias on a key, a list on its key's line (`key: - a`), `{a:1}`
  without a space, and text that goes on after a comment. A document nested more than 1000 deep, or
  whose merge keys copy more than 100,000 keys, fails too. Quote the text (`owner: "@platform"`),
  write an empty entry as `null`, and start a list on the line after its key.
