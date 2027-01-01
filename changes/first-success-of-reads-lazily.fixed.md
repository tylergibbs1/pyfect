- `first_success_of` reads the next effect from its iterable only when the one before it has
  failed. It read one ahead, so a generator built, or opened something for, an effect that never
  ran ([Effect-TS/effect#12231](https://github.com/Effect-TS/effect/pull/12231)).
