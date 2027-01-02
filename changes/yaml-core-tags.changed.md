- `yaml.parse` follows the tags `!!str`, `!!int`, `!!float`, `!!bool`, `!!null`, `!!seq` and
  `!!map`, as Effect 4.2: `!!str 8080` is `"8080"`, where the tag stayed in the text
  (`"!!str 8080"`). Content that does not match its tag fails, and so does any other tag, such as
  `!custom`. A directive other than `%YAML 1.2` was skipped and now fails, as `%YAML 1.1` means
  another reading of `yes` and `no`. Remove the tag or directive, or quote a value that starts
  with `!`.
