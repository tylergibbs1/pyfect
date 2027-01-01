- Atoms: a change outside `atom.batch` rebuilds each atom that depends on it at most once, from new
  values only. A label built from a price and from the tax on that price was first rebuilt from the new
  price and the old tax, and its listeners were given that mix before the right value. Nor is an atom
  rebuilt any more when what it reads through `with_equality` comes out equal, or when its only reader
  stops reading it in the same change. A listener that writes an atom, or runs `atom.batch`, sees the
  change in every derived atom as soon as that call returns, and two atoms that recover from a third
  one's failure no longer make it try again without end
  ([Effect-TS/effect#12410](https://github.com/Effect-TS/effect/pull/12410)).
