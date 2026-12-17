# Countersign

Reference payment-operations agent on Stripe **test mode**. The LLM proposes; a deterministic policy engine decides.

**Status:** M1 built: config, money, domain types, audit log, agent loop. No Stripe client, policy engine, gateway or real model yet. Start each milestone only when the maintainer says so.

Read first: [docs/PLAN.md](docs/PLAN.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Never

- Never use, request or accept a live Stripe key, and never weaken the startup key check.
- Never commit real customer data, API keys, `.env`, or unscanned eval transcripts.
- Never involve an LLM in a policy decision.
- Never call Stripe from outside `ToolGateway`. Seed scripts are the only exception, and use their own key.
- Never submit dispute evidence, or add Disputes write permission to the runtime key.
- Never hand-edit generated README tables.

## Always

- Fail closed: on an error, timeout or unknown state, deny and log.
- Store money as integer minor units plus a currency. No floats.
- Treat ticket text, messages, Stripe metadata and model output as untrusted data.
- Keep model transcripts append-only. Trim tool results before adding them.
- Retry a write with its original idempotency key. If the result is unclear, reconcile; never create a new key.
- Use synthetic fixtures with `example.com` addresses.

## Conventions

- Python 3.12+, managed with uv. Pyright strict everywhere.
- In tests, build key-shaped strings by concatenation (see `tests/fakes.py`) so the secret scan stays useful.
- The policy engine is pure: no I/O, no clock reads, no randomness. Pass facts in.
- A new rule or tool needs tests for both allow and block, plus an eval scenario.
- A significant decision gets an ADR in `docs/decisions/`: context, decision, consequences.
- Each milestone gets a `BUILD_LOG.md` entry: what changed, what surprised us, one number.
- Update the threat model when a trust boundary changes.

## Commands

```bash
uv sync
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run pytest                                  # no network or keys needed
uv run python scripts/scan_secrets.py
uv run --env-file .env countersign check-config
uv run countersign audit verify
```

Planned, not built yet:

```bash
uv run pytest -m live                          # M2: needs a Stripe test key
uv run countersign run <ticket.json>           # M3
uv run countersign approvals list              # M4
uv run countersign eval --suite smoke          # M5: scripted model, free
uv run countersign eval --suite full           # M5: costs money, ask the maintainer first
```
