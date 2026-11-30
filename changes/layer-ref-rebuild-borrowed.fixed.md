- `LayerRef` rebuilds its layer after `invalidate` or `refresh` while an earlier borrower
  still holds the previous build, instead of reusing it (Effect #10902).
