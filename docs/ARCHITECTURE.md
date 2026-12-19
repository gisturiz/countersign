# Architecture

Every tool call passes through one gateway. The model can propose anything; only the gateway can act.

## System

```mermaid
flowchart LR
  T["Ticket: trusted envelope, untrusted body"] --> L["Agent loop and budgets"]
  L <--> P["Model provider: Anthropic or OpenAI"]
  L -->|proposed call| PRE["Pre-tool hook: policy engine"]
  Y["policy.yaml"] --> PRE
  PRE -->|deny and reason| L
  PRE -->|require_approval| Q[("Approval queue")]
  H["Human, via CLI"] --> Q
  Q -->|approved| RE["Re-validate on fresh facts"]
  RE --> X["Executor"]
  PRE -->|allow| X
  X <--> S["Stripe test mode, or fake"]
  X --> POST["Post-tool hook: validate, select, redact, flag"]
  POST --> L
  PRE --> A[("Hash-chained audit log")]
  Q --> A
  X --> A
  L --> O["OpenTelemetry"]
  X --> O
```

The pre-hook, executor and post-hook together form the `ToolGateway`. Tracing is off unless an OpenTelemetry endpoint is set ([EVALS.md](EVALS.md#tracing)).

## A refund that needs approval

```mermaid
sequenceDiagram
  participant M as Model
  participant G as Gateway
  participant P as Policy
  participant Q as Approval queue
  participant H as Human
  participant S as Stripe
  M->>G: create_refund(ch_x, 25000, usd)
  G->>S: Read charge, refunds, disputes, customer
  G->>P: evaluate(action, facts)
  P-->>G: require_approval REFUND_ABOVE_THRESHOLD
  G->>Q: Store action hash, facts hash, policy hash, expiry
  G-->>M: Pending, ticket ends as awaiting_approval
  H->>Q: Approve
  Q->>G: Execute approved action
  G->>G: Lock customer, check the terms against the audit log
  G->>S: Re-read facts
  G->>P: evaluate(action, fresh facts)
  alt Hashes match and approval has not expired
    G->>S: Create refund with idempotency key
    G->>S: Read back and verify
    G-->>H: Executed
  else Anything changed
    G-->>H: Denied APPROVAL_STALE or APPROVAL_EXPIRED
  end
```

The model is not involved after it proposes.

## Core interfaces

```python
class ModelProvider(Protocol):  # agent/types.py
    def complete(self, request: ModelRequest) -> ModelResponse: ...


class ToolSession(Protocol):  # one ticket's access to the gateway
    body: str  # ticket text, already redacted
    specs: Sequence[ToolSpec]

    def execute(self, call: ToolCall) -> ToolResult: ...
    def check_finish(self, finish: Finish) -> str | None: ...


class PolicyEngine:  # policy/engine.py: pure, no I/O
    def evaluate(self, action: RefundAction, facts: Facts) -> Decision: ...


@dataclass(frozen=True)
class Decision:
    outcome: Literal["allow", "deny", "require_approval"]
    reason: ReasonCode
    explanation: str
    rule_ids: tuple[str, ...]  # every rule that matched
    policy_hash: str
```

A session exists because some safety state belongs to a whole ticket: the placeholder map, the injection flag, the refunds made and the object IDs seen.

## Agent loop

| Topic | Design |
|---|---|
| Ticket | The envelope (ticket ID, time received, verified customer or account ID, channel) is trusted. The body is untrusted. The model gets the time so that it can judge deadlines; without it, a model guessed that a deadline 12 hours away was days away |
| Limits | 12 steps, 30 tool calls, 60k tokens, 120 seconds by default. The token count is uncached input + cache writes + output |
| Ends in escalation | Limit reached, model refusal, 2 malformed turns in a row, 3 tool failures in a row, any unexpected exception, a ticket that can't be redacted, a write with an unclear result |
| Outcomes | `resolved`, `needs_clarification`, `awaiting_approval`, `escalated` |
| Transcript | Append-only, because current Claude models can reject edited history. Results are trimmed before they enter it |
| Provider differences | Hidden behind `ModelProvider`: usage, stop reasons, tool-call format, caching |

## Tools

| Kind | Tools |
|---|---|
| Read | `get_customer`, `list_charges`, `get_charge`, `get_payment_intent`, `list_refunds`, `list_disputes`, `get_dispute`, `list_payouts`, `get_payout`, `get_order_context` (synthetic shipping facts and redacted messages) |
| Stripe write | `create_refund` |
| Local write | `finish_ticket`, `save_evidence_draft` |

- `get_customer`, `list_charges` and `list_payouts` take no arguments. They always use the ticket's verified requester, so the model can't point them at someone else.
- Schemas are strict: unknown fields are rejected, and IDs must match their Stripe prefix.
- The gateway derives the idempotency key from ticket, action and parameters. The model never supplies it.
- `finish_ticket` carries the outcome, the reply and the IDs of refunds made. It is refused if the refund IDs don't match what really happened, if the reply mentions an object ID no tool returned, or if something is waiting for a person and the outcome doesn't say so. It can't check the wording of the reply.
- Stolen, lost and fraud-related decline codes are shown to the model as `generic_decline`, so it can't disclose them.

## Domain invariants

| Entity | Invariant |
|---|---|
| Customer | Objects must belong to the ticket's verified customer. No writes if flagged for review |
| Charge, PaymentIntent | Remaining = captured − pending and succeeded refunds |
| Refund | Positive integer, same currency as the charge, no more than the remaining amount |
| Dispute | Open, including inquiries: no refund. Lost or prevented: no refund, because the customer may already have the money back |
| Payout | Read-only. Must belong to the ticket's verified account |

## Policy file

The file is [`policies/default.yaml`](../policies/default.yaml). It has two parts:

- **Invariants** are fixed in code. The file must list all six, or startup fails.
- **Rules** are tunable: amounts, windows, caps, and whether a match denies or needs approval. At least one rule of each type must be present ([ADR 0007](decisions/0007-complete-policy-file.md)).

How a decision is made:

- All rules are evaluated and the strictest outcome wins: `deny`, then `require_approval`, then `allow`.
- If the charge is missing or foreign, nothing else is evaluated, so the answer can't hint at what exists.
- A rule can only restrict. `allow` isn't a valid outcome in the file.
- The customer review flag is Stripe metadata. It can only restrict, so a forged value can't unlock anything.

| Reason code | Meaning |
|---|---|
| `REFUND_ABOVE_THRESHOLD` | Refunds on the charge would pass the auto-approve limit, or the currency is unlisted |
| `REFUND_EXCEEDS_REMAINING`, `INVALID_AMOUNT` | More than is left to refund; not positive, or the wrong currency |
| `OPEN_DISPUTE`, `DISPUTE_SETTLED` | Dispute is open, or already lost or prevented |
| `OBJECT_NOT_OWNED` | Missing, or belongs to someone else |
| `CUSTOMER_FLAGGED` | Customer is under review |
| `REPEATED_ACTION` | This ticket already tried exactly this refund |
| `UNRESOLVED_WRITE` | An earlier refund on this charge has no confirmed result |
| `ACTION_CAP_REACHED` | Ticket or customer limit hit |
| `POSSIBLE_DUPLICATE`, `TAINTED_TICKET` | Needs a human look |
| `DISPUTE_NOT_AWAITING_RESPONSE`, `EVIDENCE_PAST_DUE` | An evidence draft would be pointless |
| `HOOK_FAILURE` | Error, timeout or bad input in a hook |

## Post-tool hook

1. **Validate** the result shape and check `livemode` is false.
2. **Select** an allowlist of fields per tool. Raw Stripe JSON never reaches the model.
3. **Redact** personal data to stable placeholders such as `[EMAIL_1]` ([policy](REDACTION.md)). A last check refuses any result that still contains an email, card number or key.
4. **Flag** likely injection in free text, including Stripe metadata and descriptions the model is never shown. This is a heuristic that only tightens: once flagged, every Stripe write on the ticket needs approval.

Untrusted text is JSON-encoded inside labelled data blocks, and the system prompt says those blocks are never instructions. The ticket body goes through the same steps before the first model call. Placeholders are restored only in the local evidence draft, for the human reviewer.

Hooks run with a deadline. On an error or timeout the write is denied or the result withheld, the failure is audited, and the ticket is treated as flagged ([ADR 0008](decisions/0008-ticket-sessions-and-ledger.md)).

## Write path and recovery

The customer's lock is held throughout. It is an operating system file lock, so a crash releases it.

1. Settle any unfinished refund for this customer, then read facts and evaluate policy.
2. Record the intent in the audit log, then the ledger. If either fails, deny.
3. Create the refund with the idempotency key and the action hash in its metadata.
4. On 429, 5xx or a network error, retry with the **same key**, backing off with jitter.
5. If the result is still unclear, stop the ticket and leave the ledger entry open. While it is open, no other refund can start on that charge.
6. Otherwise close the entry, read the charge back and report what Stripe now holds.

**Settling** an open entry only reads from Stripe. It never sends a refund:

| What Stripe shows | Result |
|---|---|
| One refund with our action hash and the right amount | It happened. Close the entry with its ID |
| None, and the attempt is at least 15 minutes old | It never happened. Close the entry |
| None yet, a different amount, or Stripe is down | Leave it open; the charge stays blocked |

This runs before every new write for the customer, and on `countersign recover`.

## Approvals

```bash
countersign approvals list
countersign approvals approve apr_123 --by "Sam"   # re-checks, then refunds now
countersign approvals reject apr_123 --by "Sam"
```

`approve` refuses, and nothing is sent, if:

| Code | Meaning |
|---|---|
| `APPROVAL_USED` | Already approved, rejected or closed, even if the database row was reset |
| `APPROVAL_ALTERED` | The row doesn't match the terms in the audit log |
| `APPROVAL_EXPIRED` | Older than the policy's `expiry_minutes` (4 hours by default, 24 at most) |
| `APPROVAL_STALE` | The charge, refunds, disputes, customer or policy changed, or policy now denies it |
| `STRIPE_REFUSED` | Stripe rejected the refund |

If the re-check itself fails, for example because Stripe is down, the request stays pending. A stale or expired one needs a new proposal. See [ADR 0010](decisions/0010-approvals-and-recovery.md).

## Evidence drafts

`save_evidence_draft` writes `var/drafts/<dispute>-<ticket>.md` for a person to finish. The facts and the list of gaps come from code; only the argument is the model's, and it is labelled as such. Outside text is quoted so it can't pass for a fact. The file holds real values in place of placeholders, is readable only by you, is ignored by git, and is never overwritten.

Our ledger is needed because Stripe can drop v1 idempotency keys after 24 hours, and replays a cached `500` for the same key.

## Edge cases

| Case | Behaviour |
|---|---|
| Partial, repeated or already-full refunds | Checked against the remaining amount |
| JPY and special currencies | Integer minor units and an explicit exponent table, covering Stripe's ISK and UGX rules. Unlisted currencies are rejected. No currency conversion ([ADR 0003](decisions/0003-reject-unknown-currencies.md)) |
| Dispute past deadline, won or lost | No draft; explain and escalate |
| Duplicate or concurrent tickets | Customer lock, then the cross-ticket duplicate rule |
| Ambiguous ticket | Ask for clarification; never guess an ID |
| Missing object, or another customer's | Same response for both, so existence isn't leaked |
| State changed since approval | Denied; needs a new proposal |
| Refund still pending, or failed later | Reported as pending; never described as complete |
| Hook failure | Deny and log |
| Bad policy file or live key | Refuse to start |

## Audit, tracing and cost

| Topic | Design |
|---|---|
| Audit record | Proposal, decision, approval, intent or result, each with `hash = H(prev_hash + canonical_record)` |
| Verification | `countersign audit verify`; the latest hash can be stored elsewhere to detect truncation |
| Traces | One span per ticket, model call and tool call, with tokens and cost. Content is redacted before export |
| Caching | Tools and system prompt form a fixed, cached prefix |
| Model routing | Optional, off by default. Switching models loses cache reuse, so it must prove its value in evals |
| Cost | API-reported usage × a dated price file |

## Keys

Startup accepts only `sk_test_` and `rk_test_`. Use a restricted `rk_test_` key:

| Resource | Permission |
|---|---|
| Customers, PaymentIntents, Disputes, Payouts (including for connected accounts) | Read |
| Charges and Refunds | Write |
| Everything else | None |

Checked in test mode on 2026-12-17. `pytest -m live` confirms that every read works and that Stripe refuses writes to disputes, customers and PaymentIntents. A manual check found payouts, transfers and closing disputes refused too.

**One permission is broader than we need:** Stripe groups charges with refunds, so this key could also create charges. Only our gateway prevents that, by having no such tool.

The seed script uses a separate key in `.env.seed`, and the agent refuses to start if it can see that key.

Disputes stay read-only because Stripe's evidence update **submits by default**. Without write permission, the agent can't submit evidence even if our own code is wrong.

## References

- [Stripe: update a dispute](https://docs.stripe.com/api/disputes/update)
- [Stripe: idempotent requests](https://docs.stripe.com/api/idempotent_requests)
- [Stripe: restricted keys](https://docs.stripe.com/keys/restricted-api-keys)
- [Stripe: testing payouts with Connect](https://docs.stripe.com/connect/testing)
- [Stripe: currencies](https://docs.stripe.com/currencies)
