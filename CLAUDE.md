# Countersign

Reference payment-operations agent on Stripe **test mode**. The LLM proposes; a deterministic policy engine decides.

**Status:** M5 nearly done: results for three models are published; the human labels for the judge check are in progress. Start each milestone only when the maintainer says so.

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
- Tool output reaches the model only through `Inspector.render`. Wrap outside text in `Untrusted`.
- Only `RefundExecutor` creates refunds, and only while the customer's lock is held.
- The policy engine is pure: no I/O, no clock reads, no randomness. Pass facts in.
- A new rule or tool needs tests for both allow and block, plus an eval scenario.
- A significant decision gets an ADR in `docs/decisions/`: context, decision, consequences.
- Each milestone gets a `BUILD_LOG.md` entry: what changed, what surprised us, one number.
- `FakeStripe` sits below the `Transport` seam. When it and Stripe disagree, fix the fake and add a contract test.
- Before upgrading the Stripe SDK, read the API changelog. A test pins the API version.
- The eval oracle must not import Countersign code. When a limit changes, change it in `evals/oracle.py` by hand.
- Never edit files in `evals/results/`. Add a run instead.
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
uv run --env-file .env countersign approvals list
uv run --env-file .env countersign approvals approve <id> --by <name>   # refunds in Stripe test mode
uv run --env-file .env countersign recover                   # only reads from Stripe
uv run --env-file .env countersign run --fake examples/tickets/refund-on-fake.json   # calls Claude, about $0.03
uv run --env-file .env.seed python scripts/seed_fixtures.py   # writes to Stripe test mode
uv run --env-file .env pytest -m live                         # needs seeded fixtures; makes one 1.00 USD test refund
```

Evals (see [docs/EVALS.md](docs/EVALS.md)):

```bash
uv run countersign eval smoke                  # scripted agents, free; run after changing policy or scenarios
uv run countersign eval report --check
uv run --env-file .env countersign eval run --model MODEL --max-usd N   # costs money, ask the maintainer first
uv run --env-file .env countersign eval judge RUN                       # costs money, ask the maintainer first
```
