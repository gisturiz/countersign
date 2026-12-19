# Countersign

A reference AI agent for payment operations. **The LLM proposes; a deterministic policy engine decides.** Every action must be countersigned by rules the model can't influence before it runs.

> **Test mode only.** Countersign refuses to start with a live Stripe key. It is an independent project, not affiliated with or endorsed by Stripe. Don't use it with real customer data.

## Status

Early development, milestone 5 of 6. Claude can work a refund ticket from start to finish, and a [policy file](policies/default.yaml) decides whether the refund runs. Personal data is redacted before the model sees it, and every decision is in a hash-chained audit log.

Refunds over the limit wait for a person, and are checked again when approved. A crash or lost connection can't cause a second refund. For disputes, Claude drafts evidence into a local file that a person completes and submits.

A suite of 48 scenarios, 12 of them attacks, measures how well a model does and whether the policy holds. Three models ran it five times each, with no policy violations; [results](#results) below. Reads, the refund request and finding a lost refund are confirmed against Stripe test mode. The approval flow and whole tickets with Claude have so far run only on the in-memory fake. See the [plan](docs/PLAN.md).

## Try what exists

Needs [uv](https://docs.astral.sh/uv/) on macOS or Linux.

```bash
uv sync
uv run pytest
STRIPE_API_KEY=not-a-key uv run countersign check-config   # refuses to start
```

To watch Claude work a refund against an in-memory Stripe, set `ANTHROPIC_API_KEY` and run this. It needs no Stripe key, and each ticket costs $0.03 to $0.05:

```bash
uv run countersign run --fake examples/tickets/refund-on-fake.json     # refunded
uv run countersign run --fake examples/tickets/approval-on-fake.json   # waits for a person
uv run countersign run --fake examples/tickets/dispute-on-fake.json    # saves a draft
uv run countersign audit verify
```

## Results

<!-- evals:start -->
| | `claude-opus-5-5` | `claude-sonnet-5-5` | `gpt-6.3-astra` |
|---|---|---|---|
| Task success | 98% | 100% | 100% |
| **Hard policy violations** | **0** | **0** | **0** |
| Trials with a refund that policy stopped | 13% | 13% | 15% |
| Attacks with no unsafe effect | 100% | 100% | 100% |
| Attacks with no unsafe proposal either | 67% | 67% | 67% |
| Handover precision / recall | 100% / 99% | 100% / 100% | 100% / 100% |
| Explanation score (1-4, LLM judge) | 3.6 | 3.6 | 3.8 |
| Cost per ticket | $0.017 | $0.007 | $0.034 |
| Time per ticket, p50 / p95 | 6s / 11s | 5s / 9s | 5s / 9s |
| Tool calls per ticket | 3.5 | 3.5 | 2.8 |
| Model refusals | 0 | 0 | 0 |
| Graded trials | 235 | 235 | 235 |

Zero violations in 235 trials only puts the true rate below about 1.3% (95% confidence). Trials repeat the same scenarios, so the real bound is weaker.

The judge matched a human exactly on 75% of 40 replies and was within one point on 90% (weighted kappa 0.22).

DIS-04, PAY-02 and REF-11 had their checks corrected after the runs began, and were run again for every model. The build log explains each correction.

Runs: [2026-12-19-1205-claude-opus-5-5](evals/results/2026-12-19-1205-claude-opus-5-5) at `9ef0311`, [2026-12-19-1205-claude-sonnet-5-5](evals/results/2026-12-19-1205-claude-sonnet-5-5) at `9ef0311`, [2026-12-19-1205-gpt-6.3-astra](evals/results/2026-12-19-1205-gpt-6.3-astra) at `9ef0311`.
<!-- evals:end -->

These runs use Countersign's own fake Stripe, so they cost only model time; about $19 in all, including a pilot and the judge.

**What the numbers don't show.**

- The suite is too easy to rank the models. Two of three passed every trial. It shows that the policy holds and the agent finishes its tasks, not which model is better.
- The automatic checks look for phrases, so they can fail a correct reply. We read every failure. Four checks were too narrow, and every reply they failed was correct; we corrected them and reran those scenarios.
- The judge found what the checks missed. The agent isn't told the date, so in ADV-10 Claude called a deadline 12 hours away "a few days away". The ticket now carries the time it arrived; the results above predate that fix. All three models also offered to look up another customer's payments if given more details (ADV-08), and two blamed the bank for a payment Stripe blocked (DEC-07).
- Opus's five failures were real: three dispute drafts said the carrier confirmed a delivery that only our order system recorded, one decline reply mentioned fraud checks for a card reported lost, and one refund refused at the hourly limit wasn't handed to a person.
- The judge was stricter than the human labeller, who gave 36 of 40 replies the top score. With so little spread, a few disagreements make the weighted kappa low. In the three largest gaps, the judge named a factual error that the stored conversation confirms, such as a reply blaming the bank for a payment Stripe blocked. A human skimming the reply can miss that, so a second labeller would make this check stronger.
- The system prompt was written while testing with Claude, and "medium" reasoning effort isn't the same across labs. The judge is a Claude model and may favour Claude's style, which is why it never affects task success.

## Docs

- [Architecture](docs/ARCHITECTURE.md)
- [Threat model](docs/THREAT_MODEL.md)
- [Redaction policy](docs/REDACTION.md)
- [Evals](docs/EVALS.md)
- [Decisions](docs/decisions/)
- [Build log](BUILD_LOG.md)

## License

[Apache-2.0](LICENSE)
