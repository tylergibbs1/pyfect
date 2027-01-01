- HTTP router: a case-insensitive route gives the right path parameters for a path that holds `İ`
  (U+0130). Its lower case is two characters long, so what followed it in the path, the rest of that
  parameter included, was cut one character off
  ([Effect-TS/effect#12323](https://github.com/Effect-TS/effect/pull/12323)).
