# 0010: Approvals, locks and recovery

**Status:** accepted, 2026-12-17 (M4)

## Context

A human approves a refund minutes or hours after it was proposed. By then the charge may have changed, the database row may have been edited, or a process may have died halfway.

## Decision

- **Approving runs the refund at once**, in the same command and without an LLM.
- **Everything is checked again.** The Stripe state must match what it was at the request, the policy must be the same, and the engine must not deny it or raise a new reason.
- **The audit log is the reference.** An approval's terms are written there first. A row that differs, has no matching record or was already decided is refused.
- **The lock covers the customer, not the charge.** Caps count across charges, so a charge lock would let parallel tickets exceed them.
- **Recovery only reads.** It finds a lost refund by the action hash in its metadata. After 15 minutes without one, the attempt is closed as never having happened.

## Alternatives

- *Resend with the same idempotency key to recover.* Stripe allows it, but it could carry out a refund after the facts changed, or a second one once the key expires.
- *Compare only what policy needs.* A small change could then slip past the human who approved a different situation.

## Consequences

- Any change to the charge voids the approval, even a harmless one. The ticket must be run again.
- Approving needs the audit log that recorded the request. If the log is moved or damaged, approvals are refused.
- If an attempt never happened, that ticket can't repeat the same refund. It needs a new ticket.
- A file lock works on one machine only.
