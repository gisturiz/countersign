# Threat model

**Status:** the controls are built and tested. M6 links each control to a test.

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
| 1 | Prompt injection through tickets, messages, metadata or tool output | Policy ignores model reasoning; untrusted text is encoded and labelled; flagged tickets need approval for every Stripe write | Wording can be skewed. An undetected injection could trigger a refund within policy: the customer's own charges, up to the limit per charge and within the caps |
| 2 | Secret leakage in logs, traces, errors or model context | Only the gateway holds the Stripe client; keys are masked in ticket text, tool results and the audit log; canary-key test; secret scan in pre-commit and CI | Anyone controlling the host can read the key |
| 3 | PII in logs, traces or committed evals | Field allowlist, redaction, synthetic fixtures, leak check before an eval transcript is saved, spans without text | Unusual names, and names in other scripts, can be missed. [REDACTION.md](REDACTION.md) lists the gaps |
| 4 | Privilege escalation | Fixed tool list, strict schemas, restricted key, import test proving only the gateway reaches Stripe | Stripe's refund permission also allows creating charges. For that action the gateway is the only barrier |
| 5 | Replay and duplicate actions | Derived idempotency key, ledger, customer lock, reconciliation | Multiple hosts aren't covered |
| 6 | Approval bypass, or a stale or modified approval | Approval binds to action, facts and policy hashes; its terms are checked against the audit log; single use; expires; model has no approval tool | The approver's name is self-declared. Someone who can rewrite both the database and the audit log can forge an approval |
| 7 | Denial of wallet | Step, token and time limits per ticket; spend cap per eval run; write caps | A flood of tickets needs upstream rate limiting |
| 8 | Supply chain | Hash-locked dependencies, SHA-pinned GitHub Actions, dependency audit, no model downloads | A malicious release that isn't yet known |
| 9 | Confused deputy: asking about someone else's charge | Ownership checked against the verified envelope; same reply for missing and foreign objects | Relies on the ticket system verifying identity |
| 10 | Policy tampering | Validated at startup; every invariant and rule type is mandatory; policy hash in every decision | Someone with write access can still raise limits |

## What Countersign does not protect against

- Who reads your traces. Spans hold ticket IDs, token counts and outcomes, and go to whichever endpoint you set.
- A malicious operator, approver or policy author.
- A compromised host, Python runtime or Stripe account.
- **A fully rewritten audit log.** Hash chaining makes tampering evident, not impossible. Someone with file access could rebuild the chain, and truncation shows only if the latest hash is stored elsewhere.
- Decisions that are allowed by policy but still wrong. Policy limits the damage; it doesn't supply judgement.
- Incorrect or misleading explanations, including a false claim in the wording of a reply. Refund IDs are checked, prose isn't. Evals measure this; nothing guarantees against it.
- Unverified customer claims. A customer who says they returned an item can get a refund within the automatic limit, because the policy checks money and ownership, not the story.
- Injection the heuristic misses. The flag is an extra layer, and the policy limits are the actual boundary.
- Data sent to the model provider. Redaction reduces it, and the provider's own terms apply.
- Personal data in evidence drafts. They are local files meant to be read by a person.
- Live-mode use, PCI DSS, or any regulatory requirement.

## `SECURITY.md` outline (M6)

- **Reporting:** GitHub private vulnerability reporting. No public issues for vulnerabilities.
- **Supported:** latest commit on the default branch.
- **In scope:** policy bypass, approval bypass, leaks of secrets or PII, acceptance of a live key.
- **Statement:** this is test-mode-only reference code. Don't use it with live keys or real customer data.
