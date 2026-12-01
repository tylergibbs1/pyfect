- An entity that disables its keep-alive and enables it again at once (`keep_alive(False)` then
  `keep_alive(True)`) stays alive. The second enable was answered as redundant and the first was
  released, so the entity could idle out while it held its resource (Effect #10883).
