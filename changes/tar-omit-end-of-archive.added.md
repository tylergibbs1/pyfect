- `tar.encode(omit_end_of_archive=True)` leaves out the two zero blocks that end an archive, for
  every fragment of a concatenated archive but the last, as Effect 4.2's
  `Tar.encode({ omitEndOfArchive: true })`
  ([Effect-TS/effect#11256](https://github.com/Effect-TS/effect/pull/11256)).
