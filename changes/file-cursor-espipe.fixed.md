- **`File` reads and writes work on pipes and FIFOs.** At the cursor (without a `position`), `read`,
  `read_alloc`, `write` and `write_all` failed there with `ESPIPE`, and so did `FileSystem.stream`
  and `FileSystem.sink`. Now the first one that does is tried again as a plain read or write, and
  that file's later ones are plain too. `write_all` never writes a byte twice for it, and a read
  with a `position` still fails. Regular files are read and written as before (Effect's #10930).
  Interrupting or timing out a read on a FIFO does not stop it, and it can take later bytes.
