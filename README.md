# Countersign

A reference AI agent for payment operations. **The LLM proposes; a deterministic policy engine decides.** Every action must be countersigned by rules the model can't influence before it runs.

> **Test mode only.** Countersign refuses to start with a live Stripe key. It is an independent project, not affiliated with or endorsed by Stripe. Don't use it with real customer data.

## Status

Early development, milestone 2 of 6. Built so far: the live-key guard, hash-chained audit log, bounded agent loop, and read-only tools that only see the ticket's own customer. The customer, charge, refund, decline and dispute reads are confirmed against Stripe test mode. **Payout reads have only run against our in-memory fake.** There is no policy engine, refund tool or real model yet. See the [plan](docs/PLAN.md).

## Try what exists

Needs [uv](https://docs.astral.sh/uv/) on macOS or Linux.

```bash
uv sync
uv run pytest
STRIPE_API_KEY=not-a-key uv run countersign check-config   # refuses to start
```

## Docs

- [Architecture](docs/ARCHITECTURE.md)
- [Threat model](docs/THREAT_MODEL.md)
- [Evals](docs/EVALS.md)
- [Decisions](docs/decisions/)
- [Build log](BUILD_LOG.md)

## License

[Apache-2.0](LICENSE)
