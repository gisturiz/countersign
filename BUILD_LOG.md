# Build log

One entry per milestone: what changed, what surprised us, and one number worth sharing.

## 2026-12-17: M1, skeleton and safety rails

**What changed.** Countersign now refuses to start with anything but a Stripe test key. It has money types that reject currencies they don't know, a hash-chained audit log, and an agent loop in which every exit except a valid final answer goes to a human. There is no Stripe access or real model yet.

**What surprised us.** Stripe's currency page lists UGX as zero-decimal, but its special-case table says 5 UGX is sent as `500`. Trusting the list alone would make an amount wrong by 100×. We follow the special case and refuse any currency the page doesn't list.

**One number.** 273 lines: the whole agent loop, in one file a reviewer can read in a sitting.

## 2026-12-17: M2, tools and fixtures

**What changed.** The agent can now look things up: ten read-only tools, all behind one gateway, and each limited to the customer or account the ticket is about. Asking for someone else's charge gives exactly the same answer as asking for one that doesn't exist. The same tests run against an in-memory Stripe and real test mode. Every live read matched the fake first time, including a payout that fails on purpose.

**What surprised us.** All our tests passed while the seed script used a parameter Stripe had already removed. The fake accepted it happily. Checking our requests against the types in Stripe's own SDK caught it, and that check is now a test. We also learned that Stripe's refund permission lets a key create charges, so the restricted key alone isn't enough.

**One number.** Zero write tools. The model can't move money until the policy engine exists to say no.
