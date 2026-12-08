- `yaml.parse` rejected the `\<tab>` escape in double-quoted scalars, read `-\t1` as the
  string `"-\t1"` and `-\tk: v` as the key `"-\tk"` (a tab after a sequence dash separates it
  from the entry, and a compact collection after it fails), and kept the comment in a plain flow
  scalar whose continuation line starts with a quote (`[b\n  'c # end\n  ]` was `["b 'c # end"]`,
  now `["b 'c"]`), as Effect 4.2.1 reads them
  ([Effect-TS/effect@24e1b04](https://github.com/Effect-TS/effect/commit/24e1b04d00660d7b515cb36f6e1437517599cdc8)).
