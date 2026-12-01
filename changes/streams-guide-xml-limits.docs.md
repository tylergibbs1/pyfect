- The streams guide's table of decoder limits lists `max_element_size` under `xml.elements()`,
  not `xml.decode()`, and `max_buffer_size` under RPC's `serialization.layer_ndjson_with()`, not
  `layer_ndjson`, which takes no options. The guide also says that elements matched by a
  namespace path keep their names as written, prefixes included.
