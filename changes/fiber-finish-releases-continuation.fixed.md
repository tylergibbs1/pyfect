- A fiber that ends no longer holds its last continuation while ending resumes a waiting fiber
  in the same call, so a closure the fiber ran (and what it captured) is freed while the waiter
  runs on, as in Effect 4.2.1.
