# Plan

**Status:** M1 to M6 done. A clean clone runs the demo in four commands, three models' results are published, and every threat-model control links to its tests.

Countersign is a reference payment-operations agent on Stripe **test mode**. The LLM proposes; a deterministic policy engine decides.

Related: [Architecture](ARCHITECTURE.md) · [Threat model](THREAT_MODEL.md) · [Evals](EVALS.md)

> This plan was written before any code, and is kept as a record of how the project was scoped. Where it differs from the code, [ARCHITECTURE.md](ARCHITECTURE.md) and the code are right. [BUILD_LOG.md](../BUILD_LOG.md) says what each milestone actually changed.

## Milestones

Effort is the coding agent's own working time, estimated from expected output size plus test runs. The maintainer's review, account setup and labelling come on top.

### M1: Skeleton and safety rails (~10 min)

| Scope | Accepted when |
|---|---|
| uv project, ruff, pyright, pytest, pre-commit, CI | CI is green on a clean clone |
| Config and Stripe key guard | Live, missing and malformed keys all refuse to start, and the key never appears in the error |
| Money and domain types | JPY and Stripe's special-case currencies are tested; no floats |
| Hash-chained audit log | Editing, deleting or reordering a middle record is detected |
| Bounded loop with a scripted model | Step, tool-call, token and time limits each end in escalation |

### M2: Tools and fixtures (~20 min)

| Scope | Accepted when |
|---|---|
| Stripe protocol with live and fake backends | The same contract tests pass on both |
| Read tools for all four ticket types | Each type can be read end to end |
| Seed script, using its own key | Running it twice creates no duplicates |
| Spikes: failed payouts through Connect; exact restricted-key permissions | Findings recorded as ADRs |

### M3: Policy engine and hooks (~20 min)

| Scope | Accepted when |
|---|---|
| Policy loader, rules, engine | Every rule has allow and block tests; an invalid or incomplete policy blocks startup |
| `ToolGateway`, pre-hook, post-hook, refund write | A fault injected into each hook results in deny plus an audit record |
| Redaction and injection flagging | Seeded PII and a canary key never reach the model, logs or traces |
| Anthropic provider | One refund ticket works end to end on the fake |
| Property tests | No generated sequence refunds more than was captured |

### M4: Approvals and recovery (~15 min)

| Scope | Accepted when |
|---|---|
| Approval queue and CLI | Expired, modified, stale and replayed approvals are all denied |
| Re-validation and execution without an LLM | An approved refund runs exactly once |
| Locks, ledger, reconciliation | Parallel tickets refund once; a crash mid-write recovers without a second refund |
| Local dispute evidence drafts | The draft lists its gaps, and nothing is sent to Stripe |

### M5: Evals and CI gates (~30 min, plus eval run time)

| Scope | Accepted when |
|---|---|
| 48 scenarios, runner, independent oracle | The oracle agent passes and the do-nothing agent fails |
| LLM judge | Agreement with 40 human labels is published |
| OpenAI provider, optional model routing | Model comparison table is generated from a run |
| Tracing and cost | Every ticket has spans, tokens and cost |
| Baseline gate | A deliberately introduced regression fails CI |

### M6: README, demo, polish (~10 min)

| Scope | Accepted when |
|---|---|
| README, SECURITY, CONTRIBUTING, configuration reference | A clean clone works in 5 commands or fewer |
| Demo script and video placeholder | The demo fits in 2 minutes |
| Threat model review against the code | Every listed control links to a test |

## Repository layout

As built:

```text
countersign/
├── README.md  SECURITY.md  CONTRIBUTING.md  BUILD_LOG.md  CLAUDE.md  LICENSE
├── policies/default.yaml          # the policy: invariants and tunable rules
├── docs/                          # architecture, threat model, evals, configuration, demo
│   └── decisions/                 # one ADR per significant decision
├── src/countersign/
│   ├── agent/                     # loop, budgets, prompts, Anthropic and OpenAI providers
│   ├── policy/                    # pure policy engine and policy-file schema
│   ├── gateway/                   # the only path to Stripe: hooks, redaction, executor,
│   │                              #   approvals, ledger, evidence drafts
│   ├── stripe_client/             # live transport and the in-memory fake
│   ├── domain/  audit/            # money and Stripe types; hash-chained audit log
│   ├── evals/                     # runner, independent oracle, judge, report
│   └── cli.py  demo.py  prices.yaml
├── evals/                         # scenarios, stored runs, baseline, human labels
├── examples/tickets/              # tickets for `countersign run --fake`
├── scripts/                       # seed_fixtures.py, scan_secrets.py
└── tests/                         # unit, property, contract, integration (live ones are marked)
```

## Decisions

Each becomes an ADR in `docs/decisions/` at the milestone that implements it.

| # | Decision | Why | Tradeoff accepted |
|---|---|---|---|
| 1 | Hand-written agent loop, no framework | The control point is the product, so readers must be able to see it | We own retries and limits |
| 2 | Typed in-process tools, not MCP | One process boundary, easier to test | Not reusable by MCP clients; an adapter over the same gateway is on the roadmap |
| 3 | One gateway holds the Stripe client | No path around the hooks | Some indirection |
| 4 | Rules in YAML, rule types in Python | Validated, typed, testable | A new rule type needs code |
| 5 | Core invariants must be present or startup fails | A policy edit can't silently remove a safety rail | Less flexible |
| 6 | Policy reads its own facts from Stripe | The model can't argue past a rule | Extra reads per write |
| 7 | SQLite for state, JSONL for audit | Atomic state plus a readable log | Single host only |
| 8 | Approved actions execute without an LLM | What was approved is exactly what runs | Follow-up messages are templated |
| 9 | Fake Stripe for CI and most evals | Reproducible, works on forks, covers hard-to-create states | The fake can drift, so contract tests run against both |
| 10 | Apache-2.0 | Permissive, with an explicit patent grant | Longer than MIT |

## Open questions

The defaults were accepted with the plan. Items marked **you** still need something from the maintainer.

| # | Question | Default | Needed by |
|---|---|---|---|
| 1 | Can Connect be enabled in the Stripe sandbox? | Yes, done | M2 |
| 2 | Which models to compare? | Claude Opus 5.5 primary, Claude Sonnet 5.5, GPT-6.3 Astra | M5, done |
| 3 | Eval budget? | $100 total cap, with confirmation before each full run | M5 |
| 4 | Auto-approve limit? | $100 / €100 / ¥15,000; any other currency needs approval | M3 |
| 5 | Stage evidence in Stripe? | No, local drafts only | M4 |
| 6 | Tracing backend? | Off by default; Langfuse through standard OpenTelemetry settings | M5 |
| 7 | Repo name? | `countersign` (done) | Before first push |
| 8 | 40 human labels for the judge check? (**you**) | Yes | M5 |

The PyPI names `countersign` and `countersign-agent` are taken, so this ships as a cloned repo and not a package.

## README outline (M6)

1. Pitch, plus the test-mode and Stripe non-affiliation disclaimer
2. Demo video (under 2 minutes)
3. Results: evals and cost, generated from a run
4. Quickstart in 5 commands or fewer, including seeding
5. Architecture and the life of a ticket
6. How the hooks work, with an annotated policy file
7. Security model and its limits
8. Configuration: environment variables and policy options
9. Limitations, non-goals, roadmap
10. Contributing and licence

Results sit above the quickstart because the target readers look for evidence first.

## Build in public

`BUILD_LOG.md` gets one dated entry per milestone: what changed, what surprised us, and one number worth sharing.
