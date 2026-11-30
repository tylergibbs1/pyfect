- `Stream.to_async_iterable`: overlapping `anext()` calls take turns, so none drops a value,
  and closing the iterator ends all of them (Effect #10891).
