- An `xml.Element` collected from events decoded with `namespaces="strict"` has its resolved
  `namespace` and `local_name`, and these and `namespaces` count in equality and show in `repr`.
  `xml.to_events` keeps the resolved name on the events, so paths in Clark notation match them, as in
  Effect. Such an element no longer equals one made with only a name, attributes and children:
  compare those fields, or decode without `namespaces="strict"`
  ([Effect-TS/effect#10684](https://github.com/Effect-TS/effect/pull/10684)).
