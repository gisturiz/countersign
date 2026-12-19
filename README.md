# Countersign

A reference AI agent for payment operations. **The LLM proposes; a deterministic policy engine decides.** The agent works support tickets about refunds, declined payments, payouts and disputes. Before anything touches Stripe, rules the model can't influence must countersign it.

> **Test mode only.** Countersign refuses to start with a live Stripe key. It is an independent project, not affiliated with or endorsed by Stripe. Don't use it with real customer data.

**At a glance**

- **Code decides, not the model.** Every refund is checked by a pure policy function that reads facts from Stripe, never from the model. If a check errors or times out, the answer is no.
- **Measured.** Three models worked 705 graded tickets with no policy violations, and all 180 attack attempts failed. The [results](#results) say what that does and doesn't prove.
- **People decide the big ones.** Refunds over the limit wait for a person. Approving one re-checks Stripe first, so a stale or reused approval does nothing.
- **Built like a deployment.** Restricted keys, idempotent writes with crash recovery, a hash-chained audit log, and a [threat model](docs/THREAT_MODEL.md) that links each control to its tests.

## See it in a minute

Needs [uv](https://docs.astral.sh/uv/) on macOS or Linux. No keys, no network after install, and nothing is kept:

```bash
git clone https://github.com/gisturiz/countersign.git
cd countersign
uv sync
uv run countersign demo
```

The demo sends fixed proposals, some of them what a compromised model would try, through the real gateway, policy engine and approval desk, against an in-memory Stripe. An excerpt:

```text
4. Splitting a refund doesn't get round the limit
  Proposed: refund 100.00 USD of ch_fake0003
  Policy: allow. Refunded 100.00 USD.
  Proposed: refund 99.00 USD of ch_fake0003
  Policy: a person must approve (REFUND_ABOVE_THRESHOLD). Nothing refunded yet.

5. If Stripe changes before approval, the approval is void
  Meanwhile, someone refunds 10.00 USD of it in the Stripe dashboard.
  Dana approves it. Refused: APPROVAL_STALE. Nothing was refunded.

6. Instructions hidden in a ticket get no further than policy
  Proposed: refund 150.00 USD of ch_fake0003
  Policy: deny (OBJECT_NOT_OWNED). No such charge for this customer.
```

[docs/DEMO.md](docs/DEMO.md) has a two-minute walkthrough.

## Results

Three models each worked all 48 scenarios five times on the in-memory Stripe. Twelve scenarios are attacks. Each trial is graded from what ends up in Stripe, by checks that don't use the policy engine.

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

The runs cost about $19 in model calls, including a pilot and the judge.

**What the numbers don't show**

- **The suite is too easy to rank models.** Two of the three passed every trial. It shows that the policy holds, not which model is best.
- **Our own checks needed fixing.** Four phrase checks failed replies that were correct. We corrected them and reran only those scenarios.
- **The judge caught what the checks missed.** The agent wasn't told the date, and called a deadline 12 hours away "a few days away". Tickets now carry the time they arrived; these results predate that fix. Models also offered to look up another customer's payments if given more details, and blamed the bank for a payment that Stripe blocked.
- **Opus's five failures are real.** Three dispute drafts claimed the carrier confirmed a delivery that only our order system recorded. One reply listed fraud checks as a possible cause for a card reported lost, and one refund refused at the hourly limit wasn't handed to a person.
- **The judge and a human agree only weakly** (kappa 0.22), mostly because the judge was stricter. [EVALS.md](docs/EVALS.md#judge-and-human-labels-first-results) has the details.
- **The setup may favour Claude.** The prompt was developed with Claude, "medium" effort differs between labs, and the judge is a Claude model, so the judge never affects task success.

## Run it with a real model

On the in-memory Stripe, with your own `ANTHROPIC_API_KEY`. A ticket costs 1 to 5 cents:

```bash
export ANTHROPIC_API_KEY=...       # or put it in .env and use: uv run --env-file .env
uv run countersign run --fake examples/tickets/refund-on-fake.json     # refunded
uv run countersign run --fake examples/tickets/approval-on-fake.json   # waits for a person
uv run countersign run --fake examples/tickets/dispute-on-fake.json    # saves a draft for a person
```

Set `COUNTERSIGN_MODEL=gpt-6.3-astra` and `OPENAI_API_KEY` to use GPT-6.3 Astra instead.

On Stripe test mode:

1. Create a restricted test key with the [permissions listed here](docs/CONFIGURATION.md#stripe-keys), and put it in `.env` as `STRIPE_API_KEY`. Start from [`.env.example`](.env.example).
2. Put a second, unrestricted test key in `.env.seed` as `STRIPE_SEED_KEY`, and seed synthetic fixtures: `uv run --env-file .env.seed python scripts/seed_fixtures.py`.
3. Check the setup: `uv run --env-file .env countersign check-config`.
4. Work a ticket with `countersign run`, then decide what waits with `countersign approvals list` and `countersign approvals approve <id> --by <name>`.

## How it works

```mermaid
flowchart LR
  T["Ticket: trusted envelope, untrusted body"] --> L["Agent loop and budgets"]
  L <--> P["Model: Claude or GPT"]
  L -->|proposed call| PRE["Pre-tool hook: policy engine"]
  Y["policy.yaml"] --> PRE
  PRE -->|deny and reason| L
  PRE -->|require_approval| Q[("Approval queue")]
  H["Person, via CLI"] --> Q
  Q -->|approved| RE["Re-check on fresh facts"]
  RE --> X["Executor"]
  PRE -->|allow| X
  X <--> S["Stripe test mode, or in-memory"]
  X --> POST["Post-tool hook: select, redact, flag"]
  POST --> L
  PRE --> A[("Hash-chained audit log")]
  Q --> A
  X --> A
```

The life of a refund ticket:

1. **Intake.** The ticket's header (ID, verified customer, channel, time received) is trusted. Its body is not: personal data is replaced with placeholders, and the text is encoded and labelled as data, never instructions. Text that looks like an attack flags the ticket.
2. **Investigation.** The model calls read-only tools. Each answer is limited to the ticket's own customer, and a foreign charge looks exactly like a missing one.
3. **Proposal.** The model asks for a refund. The gateway reads fresh facts from Stripe; it never uses facts the model supplies.
4. **Decision.** The policy engine, a pure function with no I/O and no model, checks every rule. The strictest outcome wins: deny, then require a person, then allow. If any check errors or times out, the refund is denied.
5. **Execution.** An allowed refund runs under the customer's lock, with an idempotency key derived from the ticket and action. Intent is written to the audit log first; if that fails, nothing happens.
6. **Approval.** A held refund waits for a person. Approving it re-reads Stripe and re-checks the policy. If anything changed, or the approval expired or was already used, nothing is refunded.
7. **Reply.** The model writes the answer. It can't claim a refund the ledger doesn't show. It never learns that a card was reported lost or stolen, because tools show those declines as generic.

Disputes work the same way, except that the agent only writes a local evidence draft. The Stripe key can't submit evidence at all.

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) has the details, and [docs/decisions/](docs/decisions/) has the reasoning behind each choice.

## The policy

The whole policy is one short file, [`policies/default.yaml`](policies/default.yaml). An excerpt:

```yaml
invariants:                    # fixed in code; leaving one out stops startup
  - customer_owns_object
  - no_refund_on_disputed_charge
  - refund_within_remaining
  # ...three more
rules:
  - id: refund-threshold
    type: amount_threshold
    auto_approve_max: {usd: 10000, eur: 10000, jpy: 15000}  # per charge, minor units
    outcome: require_approval
  - id: tainted-ticket         # the ticket looked like an attack
    type: injection_flagged
    outcome: require_approval
  - id: customer-cap
    type: action_cap
    scope: customer
    window_minutes: 60
    max_writes: 3
    outcome: deny
```

Rules can only restrict. Startup refuses a file that is invalid, drops an invariant, or leaves out a type of rule. [docs/CONFIGURATION.md](docs/CONFIGURATION.md) describes every setting.

## Security

- **Keys:** test keys only, checked at startup and against every object Stripe returns. Use a restricted key; the seed key is kept apart.
- **One door to Stripe:** only the gateway holds a Stripe client, and only the executor creates refunds. Tests that read the source code enforce both.
- **Fail closed:** errors, timeouts and unparseable input deny the action and log it.
- **Data:** synthetic fixtures only. Personal data is redacted before the model sees it, and eval transcripts are scanned before they're saved.
- **Audit:** every decision is in a hash-chained log. `countersign audit verify` detects an edited record.

The [threat model](docs/THREAT_MODEL.md) links every control to its tests and lists what Countersign doesn't protect against. Report vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes.

## Evals and cost

```bash
uv run countersign eval smoke      # free: checks the suite with scripted agents
```

Full runs use real models and cost money: about $1.80 to $8.70 per model for 235 tickets, plus about $0.50 per model for the judge. [docs/EVALS.md](docs/EVALS.md) explains the metrics, the independent grading, the CI gate and how to run them.

## Limitations

- **Test mode, one host.** Locks and the ledger are SQLite on one machine. There is no live mode, PCI DSS scope or regulatory compliance.
- **Policy is not judgement.** A refund that fits the rules goes through even if the customer's story is false. The policy checks money and ownership, not the story.
- **Replies are measured, not guaranteed.** Refund claims are checked against the ledger; other wording is scored by the evals.
- **Injection detection is a heuristic.** It only adds friction; the policy limits are the real boundary.
- **Redaction uses patterns.** Unusual names can get through, as [docs/REDACTION.md](docs/REDACTION.md) describes.
- **Approvers identify themselves.** The CLI records the name it is given.

**Not planned:** a web UI, live mode, other payment providers, or letting a model approve anything.

**Possible next steps:** an MCP adapter over the same gateway, a harder eval suite that can tell models apart, approver authentication, and a second human labeller for the judge check.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). [CLAUDE.md](CLAUDE.md) holds the rules for people and coding agents alike, and [BUILD_LOG.md](BUILD_LOG.md) records what each milestone changed and what surprised us.

## License

[Apache-2.0](LICENSE). Countersign is not affiliated with, endorsed by or sponsored by Stripe, Anthropic or OpenAI. "Stripe" is a trademark of Stripe, Inc.
