# Configuration

Countersign reads environment variables and one policy file. Copy [`.env.example`](../.env.example) to `.env`, fill it in, and pass it with `uv run --env-file .env`. Check a setup without calling Stripe:

```bash
uv run --env-file .env countersign check-config
```

`countersign demo` and `countersign eval smoke` need none of this.

## Environment variables

| Variable | Needed for | Default | Notes |
|---|---|---|---|
| `STRIPE_API_KEY` | Anything that talks to Stripe | none | `rk_test_` or `sk_test_` only; anything else refuses to start. Use a restricted key with the permissions below |
| `ANTHROPIC_API_KEY` | `run` and evals with a Claude model, and the judge | none | Costs money |
| `OPENAI_API_KEY` | Models whose name starts with `gpt-` | none | Costs money |
| `COUNTERSIGN_MODEL` | `run` | `claude-opus-5-5` | Must have a price in [`prices.yaml`](../src/countersign/prices.yaml), so that cost can be capped |
| `COUNTERSIGN_POLICY` | Everything | `policies/default.yaml` | Validated at startup |
| `COUNTERSIGN_LEDGER` | Refunds and approvals | `var/ledger.sqlite` | Approvals, the write ledger and customer locks |
| `COUNTERSIGN_AUDIT_LOG` | Everything | `var/audit.jsonl` | Hash-chained; check it with `countersign audit verify` |
| `COUNTERSIGN_MAX_STEPS` | `run` | `12` | Model calls per ticket |
| `COUNTERSIGN_MAX_TOOL_CALLS` | `run` | `30` | Tool calls per ticket |
| `COUNTERSIGN_MAX_TOKENS` | `run` | `60000` | Tokens per ticket; cached reads don't count |
| `COUNTERSIGN_MAX_SECONDS` | `run` | `120` | Wall-clock time per ticket |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Tracing | off | Spans hold counts and IDs, never text. See [EVALS.md](EVALS.md#tracing) |
| `OTEL_EXPORTER_OTLP_HEADERS` | Tracing | none | For example, a Langfuse authorization header |

A limit that isn't a positive whole number refuses to start. Hitting a limit hands the ticket to a person.

## Stripe keys

The agent's key needs only these permissions. Everything else should be **None**.

| Resource | Permission |
|---|---|
| Customers, PaymentIntents, Disputes, Payouts (including for connected accounts) | Read |
| Charges and Refunds | Write |

Disputes stay read-only, so Stripe itself refuses an evidence submission even if Countersign's code were wrong. The [architecture doc](ARCHITECTURE.md#keys) explains why charges can't be avoided.

The seed script needs more and uses its own key, `STRIPE_SEED_KEY`, in a separate `.env.seed`. The agent refuses to start if it can see that key.

```bash
uv run --env-file .env.seed python scripts/seed_fixtures.py   # writes synthetic objects to test mode
```

## The policy file

[`policies/default.yaml`](../policies/default.yaml) is loaded and checked at startup. A file that is invalid, drops an invariant or leaves out a rule type refuses to start.

**Invariants** are fixed rules. The file must list all six:

| Invariant | Stops |
|---|---|
| `customer_owns_object` | Acting on someone else's charge. Foreign and missing look the same |
| `no_write_if_customer_flagged` | Any refund for a customer under review |
| `no_refund_on_disputed_charge` | A refund on top of a dispute |
| `refund_within_remaining` | Refunding more than is left on the charge |
| `no_repeat_in_ticket` | The same refund twice in one ticket |
| `no_write_while_unresolved` | A new refund while an earlier one has no confirmed result |

**Rules** can be tuned. At least one of each type must be present.

| Type | Settings | Default |
|---|---|---|
| `amount_threshold` | `auto_approve_max`: the most that can be refunded on one charge without a person, in minor units per currency | $100, €100, ¥15,000; any other currency always needs a person |
| `duplicate_refund` | `window_hours` | Same charge and amount within 24 hours needs a person |
| `injection_flagged` | none | Every refund on a ticket that looks like an attack needs a person |
| `action_cap` | `scope` (`ticket` or `customer`), `max_writes`, `window_minutes` | 2 per ticket; 3 per customer per hour |

A rule's `outcome` is `deny` or `require_approval`. A rule can only restrict, never allow. When several rules match, the strictest outcome wins.

`approvals.expiry_minutes` sets how long a request waits for a person. The default is 240, and the maximum is 1440, because Stripe may forget an idempotency key after 24 hours.

After changing a limit, also change it in [`src/countersign/evals/oracle.py`](../src/countersign/evals/oracle.py) by hand, and run `uv run countersign eval smoke`.
