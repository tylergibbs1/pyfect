- `cluster`: runners no longer keep memory for each persisted request sent with `.discard` that
  duplicates a request still in progress. The runner remembered under which id the first request
  was stored, and forgot it only when a reply arrived, which a discarded call never gets
  (Effect-TS/effect#11876).
