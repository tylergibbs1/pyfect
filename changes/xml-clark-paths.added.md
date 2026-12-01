- `encoding.xml.elements` paths can match namespaces in Clark notation (from Effect #10684):
  `{uri}local` matches an element's namespace and local name, `{*}local` the local name in any
  namespace or none, and `{}local` in no namespace. These paths need events decoded with
  `namespaces="strict"`; any start tag without a `local_name` fails with `"InvalidEvent"`.
  Other paths match names as written, as before.
