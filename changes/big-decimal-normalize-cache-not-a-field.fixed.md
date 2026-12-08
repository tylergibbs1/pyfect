- `BigDecimal`: the cached `normalize()` result is no longer a dataclass field, so
  `dataclasses.fields`, `asdict` and `astuple` see only `value` and `scale`; `asdict` of a
  decimal that is its own normalized form recursed forever. Pickling and copying keep working,
  and values pickled by 0.7.8 and earlier still load
  ([Effect-TS/effect#11616](https://github.com/Effect-TS/effect/pull/11616)).
