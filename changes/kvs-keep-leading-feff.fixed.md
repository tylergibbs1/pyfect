- `key_value_store.layer_file_system` and `layer_sql` keep a leading U+FEFF in a string value;
  `get` dropped it, while `get_bytes` returned it. Values stored before read back whole, and any
  other value reads as it did ([Effect-TS/effect#10898](https://github.com/Effect-TS/effect/pull/10898)).
