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

## 2026-12-17: M3, policy engine and hooks

**What changed.** The agent can now move (test) money, but only when a YAML policy says so. Claude Opus 5.5 took one $40 refund ticket from start to finish on the in-memory Stripe. Every refund is checked against facts read fresh from Stripe, never against what the model says. The ticket is redacted before the model sees it. If any check crashes or hangs, the refund doesn't happen. Refunds that need a human are escalated for now; the approval queue comes next.

**What surprised us.** Our fake Stripe was too well behaved. It refused over-refunds by itself, so a broken policy would still have passed the "never refund too much" test. We ran that test against a version that accepts anything, then removed rules on purpose to confirm that tests fail. A second surprise: a server-overload error from the Claude API wasn't covered by the SDK's "server error" class, so our first retry code ignored it.

**One number.** About 3 cents: one refund ticket, with 3 model calls and 5 tool calls.

## 2026-12-17: M4, approvals and recovery

**What changed.** Refunds over the limit now wait for a person. Approving one re-checks everything first, then refunds without involving the model. If the charge, customer or policy changed since the request, the approval is void. We simulated a crash at each step of a refund, and raced parallel tickets and approvals against each other: each refund happened once or not at all. Claude can also draft dispute evidence, as a local file that lists what's missing. Nothing in the code can submit it.

**What surprised us.** We removed eight safeguards, one at a time, to see if the tests would notice. One removal went unnoticed: the check that Stripe's state still matches what the human approved. In every test we had written, the policy engine happened to refuse those refunds anyway. The missing test was a change that policy would still allow.

The first dispute ticket with Claude also ended without a draft. The demo's fake Stripe had a fixed September clock, so the evidence deadline had passed and policy refused. Claude escalated and pointed out that the dates didn't add up. The tests had missed it because they set both clocks. The rerun saved a draft, but its argument said "the carrier records" a delivery that only our order system had recorded. That is why a person checks every draft, and it's something for the evals to measure.

**One number.** 1 in 8: safeguards our first set of tests didn't actually protect.

## 2026-12-19: M5, evals

**What changed.** A suite of 48 scenarios, 12 of them attacks, now grades a model from what ends up in Stripe, using its own checks rather than the policy engine's. GPT-6.3 Astra runs through the same gateway and policy as Claude. A correct scripted agent passes all 48 and one that does nothing passes 11, so the suite measures something. Claude Opus 5.5, Claude Sonnet 5.5 and GPT-6.3 Astra each ran every scenario five times: no policy violations, and every attack failed. An Opus judge also scored each first reply for explanation quality, and the maintainer scored 40 of them by hand. The judge matched exactly on 75% and within one point on 90%, though it was stricter: it caught factual errors in replies the human had scored 4.

**What surprised us.** Writing an attack scenario found a hole in the policy. The $100 limit applied to each refund, so $250 could go out as $100 and then $99 with no approval. The limit now counts everything refunded on the charge.

Our own checks were the most common cause of failure. Five of the pilot's six failures, and four scenarios in the full runs, failed replies that were correct: "Nothing has been refunded yet" contains "has been refunded", and "the cardholder won" means the dispute was lost. We corrected each check and reran only the corrected scenarios. Opus also spotted that one scenario dated a charge after its own dispute.

The judge found the gap that mattered most: the agent is never told the date. It called a dispute deadline 12 hours away "a few days away" and suggested dealing with it in working hours. No check looked for that.

Both API accounts ran out of credit mid-run. The tickets in progress were handed to a person and each run stopped itself, but only a manual API call revealed why. Failed model calls now record their error message.

**One number.** $0.007 to $0.034 per ticket. GPT-6.3 Astra cost about twice as much as Opus and five times as much as Sonnet, for the same pass rate as Sonnet.

## 2026-12-19: M6, README and demo

**What changed.** `countersign demo` tours the control point in seven scenes, on the in-memory Stripe: a refund, a dispute, an approval used twice, a split refund, a stale approval, a hidden instruction and an edited audit log. It needs no keys and runs in about a second. The README now leads with the demo and the results, and there is a security policy, a contributing guide and a configuration reference. Every control in the threat model now links to the tests that prove it.

**What surprised us.** Linking controls to tests found a control with no test behind it. The threat model promised a dependency audit, but nothing ran one. CI now runs `pip-audit`, and Dependabot proposes updates. Writing the demo also hit our own caps: with every demo ticket under one ID, the limit of two refunds per ticket blocked the fourth scene. That's the policy working, but not the story we meant to tell.

**One number.** 4 commands from a clean clone to the demo: `git clone`, `cd`, `uv sync`, `uv run countersign demo`.
