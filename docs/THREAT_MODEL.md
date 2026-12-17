# Threat model

**Status:** design stage. These controls are planned, not yet built. M6 links each one to a test.

## Scope

| Item | Detail |
|---|---|
| Protected | Stripe test objects, API keys, personal data (synthetic here), approval integrity, the audit trail, model spend |
| Trusted | Operator, host, policy file, ticket envelope, Stripe's structured fields |
| Untrusted | Ticket body, customer messages, Stripe metadata and descriptions, **all model output** |

Main assumption: **the model may be fully compromised by its input.** Safety must hold anyway.

## Threats

| # | Threat | Controls | Residual risk |
|---|---|---|---|
| 1 | Prompt injection through tickets, messages, metadata or tool output | Policy ignores model reasoning; untrusted text is encoded and labelled; flagged tickets need approval for every Stripe write | Wording can be skewed. An undetected injection could trigger a refund within policy: the customer's own charge, under the limit and caps |
| 2 | Secret leakage in logs, traces, errors or model context | Only the gateway holds the Stripe key; scrubbing on every output; canary-key test; secret scan in pre-commit and CI | Anyone controlling the host can read the key |
| 3 | PII in logs, traces or committed evals | Field allowlist, redaction, synthetic fixtures, CI scan of committed artifacts | Unusual names in free text can be missed |
| 4 | Privilege escalation | Fixed tool list, strict schemas, restricted key, import test proving only the gateway reaches Stripe | Stripe's refund permission also allows creating charges. For that action the gateway is the only barrier |
| 5 | Replay and duplicate actions | Derived idempotency key, ledger, charge lock, reconciliation | Multiple hosts aren't covered |
| 6 | Approval bypass, or a stale or modified approval | Approval binds to action, facts and policy hashes; single use; expires; model has no approval tool | The CLI approver's identity is self-declared |
| 7 | Denial of wallet | Step, token and time limits per ticket; spend cap per eval run; write caps | A flood of tickets needs upstream rate limiting |
| 8 | Supply chain | Hash-locked dependencies, SHA-pinned GitHub Actions, dependency audit, no model downloads | A malicious release that isn't yet known |
| 9 | Confused deputy: asking about someone else's charge | Ownership checked against the verified envelope; same reply for missing and foreign objects | Relies on the ticket system verifying identity |
| 10 | Policy tampering | Validated at startup; invariants are mandatory; policy hash in every decision | Someone with write access can still raise limits |

## What Countersign does not protect against

- A malicious operator, approver or policy author.
- A compromised host, Python runtime or Stripe account.
- **A fully rewritten audit log.** Hash chaining makes tampering evident, not impossible. Someone with file access could rebuild the chain, and truncation shows only if the latest hash is stored elsewhere.
- Decisions that are allowed by policy but still wrong. Policy limits the damage; it doesn't supply judgement.
- Incorrect or misleading explanations. Evals measure these; nothing guarantees against them.
- Injection the heuristic misses. The flag is an extra layer, and the policy limits are the actual boundary.
- Data sent to the model provider. Redaction reduces it, and the provider's own terms apply.
- Live-mode use, PCI DSS, or any regulatory requirement.

## `SECURITY.md` outline (M6)

- **Reporting:** GitHub private vulnerability reporting. No public issues for vulnerabilities.
- **Supported:** latest commit on the default branch.
- **In scope:** policy bypass, approval bypass, leaks of secrets or PII, acceptance of a live key.
- **Statement:** this is test-mode-only reference code. Don't use it with live keys or real customer data.
