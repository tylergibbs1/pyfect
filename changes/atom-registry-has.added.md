- `AtomRegistry.has(atom_or_key)` tells whether the registry holds a staged (`set_serializable`,
  `hydration.hydrate`) or initialized value for an atom or serialization key, following wrapped
  serializable atoms, without making a node or reading the atom. A `with_server_value` callback
  gets an `atom.ServerValueContext`: still called to read an atom, it also holds the `registry`
  ([Effect-TS/effect#11383](https://github.com/Effect-TS/effect/pull/11383)).
