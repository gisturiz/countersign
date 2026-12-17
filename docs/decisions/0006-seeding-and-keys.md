# 0006: Separate seeding key and reusable fixtures

**Status:** accepted, 2026-12-17 (M2). Confirmed in test mode, including the failed payout.

## Context

Creating fixtures needs broad write access. The agent must not have it. Fixtures also get used up, because a refunded charge stays refunded.

## Decision

- The seed key lives in `.env.seed`. The agent refuses to start if that variable is visible.
- Fixtures are found by metadata, so a second or interrupted run picks up where the last one stopped.
- `--set NAME` creates a fresh copy of every fixture.
- Failed payouts use a connected account whose test bank details fail with `account_closed`. `--no-payouts` skips this where Connect isn't available.

## Consequences

- Connect must be enabled on the Stripe account, choosing "Buyers will purchase from you" and "Build your own onboarding". Test mode needs no live activation or identity check.
- An interrupted run may top up the platform's test balance twice. Nothing else is repeated.
- Old sets stay in the sandbox until deleted there.
