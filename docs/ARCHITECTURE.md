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

The pre-hook, executor and post-hook together form the `ToolGateway`. The approval queue, re-validation and tracing aren't built yet (M4 and M5).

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
  G->>G: Lock charge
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
| Ticket | The envelope (ticket ID, verified customer or account ID, channel) is trusted. The body is untrusted |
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
| Local write | `finish_ticket`, `save_evidence_draft` (M4) |

- `get_customer`, `list_charges` and `list_payouts` take no arguments. They always use the ticket's verified requester, so the model can't point them at someone else.
- Schemas are strict: unknown fields are rejected, and IDs must match their Stripe prefix.
- The gateway derives the idempotency key from ticket, action and parameters. The model never supplies it.
- `finish_ticket` carries the outcome, the reply and the IDs of refunds made. It is refused if the refund IDs don't match what really happened, if the reply mentions an object ID no tool returned, or if a refund needed approval and the outcome isn't `escalated`. It can't check the wording of the reply.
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
| `REFUND_ABOVE_THRESHOLD` | Over the auto-approve limit, or the currency is unlisted |
| `REFUND_EXCEEDS_REMAINING`, `INVALID_AMOUNT` | More than is left to refund; not positive, or the wrong currency |
| `OPEN_DISPUTE`, `DISPUTE_SETTLED` | Dispute is open, or already lost or prevented |
| `OBJECT_NOT_OWNED` | Missing, or belongs to someone else |
| `CUSTOMER_FLAGGED` | Customer is under review |
| `REPEATED_ACTION` | This ticket already tried exactly this refund |
| `UNRESOLVED_WRITE` | An earlier refund on this charge has no confirmed result |
| `ACTION_CAP_REACHED` | Ticket or customer limit hit |
| `POSSIBLE_DUPLICATE`, `TAINTED_TICKET` | Needs a human look |
| `APPROVAL_STALE`, `APPROVAL_EXPIRED` | Approval no longer valid (M4) |
| `HOOK_FAILURE` | Error, timeout or bad input in a hook |

## Post-tool hook

1. **Validate** the result shape and check `livemode` is false.
2. **Select** an allowlist of fields per tool. Raw Stripe JSON never reaches the model.
3. **Redact** personal data to stable placeholders such as `[EMAIL_1]` ([policy](REDACTION.md)). A last check refuses any result that still contains an email, card number or key.
4. **Flag** likely injection in free text, including Stripe metadata and descriptions the model is never shown. This is a heuristic that only tightens: once flagged, every Stripe write on the ticket needs approval.

Untrusted text is JSON-encoded inside labelled data blocks, and the system prompt says those blocks are never instructions. The ticket body goes through the same steps before the first model call. From M4, placeholders are restored only in the local evidence draft, for the human reviewer.

Hooks run with a deadline. On an error or timeout the write is denied or the result withheld, the failure is audited, and the ticket is treated as flagged ([ADR 0008](decisions/0008-ticket-sessions-and-ledger.md)).

## Write path and recovery

1. Read facts, evaluate policy.
2. Record the intent in the audit log, then the ledger. If either fails, deny.
3. Create the refund with the idempotency key and the action hash in its metadata.
4. On 429, 5xx or a network error, retry with the **same key**, backing off with jitter.
5. If the result is still unclear, stop the ticket and leave the ledger entry open. While it is open, no other refund can start on that charge.
6. Otherwise close the entry, read the charge back and report what Stripe now holds.

**M4 adds:** a charge lock held from step 1 to step 6, and reconciliation, which settles open entries by looking for the action hash in the charge's refunds. Until then an open entry needs a human. Two tickets running at once could both pass the customer cap or the duplicate rule, because both can read facts before either records its intent.

Our ledger is needed because Stripe can drop v1 idempotency keys after 24 hours, and replays a cached `500` for the same key.

## Edge cases

| Case | Behaviour |
|---|---|
| Partial, repeated or already-full refunds | Checked against the remaining amount |
| JPY and special currencies | Integer minor units and an explicit exponent table, covering Stripe's ISK and UGX rules. Unlisted currencies are rejected. No currency conversion ([ADR 0003](decisions/0003-reject-unknown-currencies.md)) |
| Dispute past deadline, won or lost | No draft; explain and escalate |
| Duplicate or concurrent tickets | Cross-ticket duplicate rule; charge lock from M4 |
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
