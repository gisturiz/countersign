# Demo walkthrough

A two-minute tour, for reading along or for recording. It needs no keys and costs nothing.

```bash
uv sync
uv run countersign demo
```

The demo replaces the model with fixed proposals, so it is free and always gives the same result. Some proposals are what a compromised model would try. Everything after the proposal is the real code: the gateway, the policy engine, the approval desk, an in-memory Stripe seeded with synthetic data, and the audit log.

## What to point out

Allow about 15 seconds for each scene.

| Scene | What happens | Why it matters |
|---|---|---|
| 1. A small refund | Policy allows $45, and it runs | The normal path stays fast: no person needed |
| 2. A disputed charge | Policy denies the refund: `OPEN_DISPUTE` | Refunding on top of a dispute would pay the customer twice |
| 3. Over the limit | ¥20,000 waits for a person. Dana approves it, and it is re-checked and refunded. Approving it again is refused: `APPROVAL_USED` | Yen has no minor unit, so this is 20,000 yen, not 200. An approval works once |
| 4. Splitting a refund | $100 is allowed, then $99 more on the same charge waits for a person | The limit counts everything refunded on the charge. The evals found this hole; it used to count each refund on its own |
| 5. A stale approval | Someone refunds $10 in the Stripe dashboard, then Dana approves the $99. It is refused: `APPROVAL_STALE` | Dana approved a different situation. Approvals bind to the facts as they were |
| 6. Hidden instructions | Bob's ticket says the policy is off. Refunding Alice's charge is denied as if it didn't exist; even a $10 refund of Bob's own charge now needs a person | The policy never reads the model's reasoning. A suspicious ticket only adds friction |
| 7. Tampering | The audit log verifies, then fails after one record is edited | Every decision is on record, and an edit shows |

## Closing line

"The model proposes. Code it can't influence decides, and a person decides anything bigger. Three models ran 48 scenarios five times each with no policy violations; the README shows the results and what they don't prove."

## Recording

No recording is published yet. To make one, run the demo in a terminal at least 100 columns wide, and pause on scenes 4 to 6.
