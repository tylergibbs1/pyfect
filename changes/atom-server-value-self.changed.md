- The callback of `atom.with_server_value(read)` gets the atom being read as its second argument, as
  Effect's does, so that one callback can serve many atoms. Write `lambda get, self: ...` where you
  wrote `lambda get: ...`.
