- `xml.elements`' error for an invalid name in its path gives the real reason when the name has
  a `{` and a `}` but doesn't start with `{`: `" {urn:a}b"` says there is whitespace before the
  `{`, and `"a{b}c"` says braces are only allowed in a namespace at the start. Both gave a reason
  about the `}`. The names it rejects are the same.
