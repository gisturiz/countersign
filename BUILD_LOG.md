# Build log

One entry per milestone: what changed, what surprised us, and one number worth sharing.

## 2026-12-17: M1, skeleton and safety rails

**What changed.** Countersign now refuses to start with anything but a Stripe test key. It has money types that reject currencies they don't know, a hash-chained audit log, and an agent loop in which every exit except a valid final answer goes to a human. There is no Stripe access or real model yet.

**What surprised us.** Stripe's currency page lists UGX as zero-decimal, but its special-case table says 5 UGX is sent as `500`. Trusting the list alone would make an amount wrong by 100×. We follow the special case and refuse any currency the page doesn't list.

**One number.** 273 lines: the whole agent loop, in one file a reviewer can read in a sitting.
