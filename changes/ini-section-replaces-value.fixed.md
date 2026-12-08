- `ini.parse`: a `[section]` named like an earlier value or list replaces it, empty sections
  included, where a property in such a section raised `TypeError` and an empty one kept the
  value; repeated sections still merge, as in Effect 4.2.1
  ([Effect-TS/effect#11249](https://github.com/Effect-TS/effect/pull/11249)).
