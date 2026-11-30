- Tests only: `atom.subscription_ref` setters already run on a fiber, so they queue behind an
  update holding the ref (Effect #10893).
