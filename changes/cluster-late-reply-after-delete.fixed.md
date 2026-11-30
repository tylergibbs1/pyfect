- `SqlMessageStorage` no longer stores a reply that arrives after `delete_processed` removed its
  request. Retention never deleted those replies (Effect #10985). 0.7.0 runners lack the check,
  so during a rolling upgrade they can still store such replies: the fix is complete once every
  runner is updated. It doesn't remove replies stored that way earlier, and `delete_processed`
  still doesn't either.
