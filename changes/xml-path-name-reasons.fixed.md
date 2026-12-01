- `xml.elements`' error for an invalid name in its path now says why the name is invalid:
  `"{urn:a}*"` adds `(the local name cannot be "*")`. The rest of the message, its `ValueError`
  type and the names it rejects are the same.
