- A PostgreSQL session whose pin (`reserve`, `pin`) is released inside a transaction it began
  is now closed and replaced instead of handing that open transaction to the next checkout,
  as Effect does; a transaction open before the pin is still the caller's. The error is
  "PgConnection: Pinned connection released inside a transaction".
