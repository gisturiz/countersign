# Countersign

A reference AI agent for payment operations. **The LLM proposes; a deterministic policy engine decides.** Every action must be countersigned by rules the model can't influence before it runs.

> **Test mode only.** Countersign refuses to start with a live Stripe key. It is an independent project, not affiliated with or endorsed by Stripe. Don't use it with real customer data.

## Status

Early development, milestone 5 of 6. Claude can work a refund ticket from start to finish, and a [policy file](policies/default.yaml) decides whether the refund runs. Personal data is redacted before the model sees it, and every decision is in a hash-chained audit log.

Refunds over the limit wait for a person, and are checked again when approved. A crash or lost connection can't cause a second refund. For disputes, Claude drafts evidence into a local file that a person completes and submits.

A suite of 48 scenarios, 12 of them attacks, measures how well a model does and whether the policy holds. It runs on Claude and OpenAI models; no results are published yet. Reads, the refund request and finding a lost refund are confirmed against Stripe test mode. The approval flow and whole tickets with Claude have so far run only on the in-memory fake. See the [plan](docs/PLAN.md).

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
_No full run has been published yet._
<!-- evals:end -->

## Docs

- [Architecture](docs/ARCHITECTURE.md)
- [Threat model](docs/THREAT_MODEL.md)
- [Redaction policy](docs/REDACTION.md)
- [Evals](docs/EVALS.md)
- [Decisions](docs/decisions/)
- [Build log](BUILD_LOG.md)

## License

[Apache-2.0](LICENSE)
