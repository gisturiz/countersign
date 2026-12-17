# 0008: One gateway session per ticket, and a ledger before locks

**Status:** accepted, 2026-12-17 (M3)

## Context

Some safety state belongs to a whole ticket: placeholders, the injection flag and the refunds made. Caps and repeat checks also need memory that outlives a ticket. The plan put the ledger in M4.

## Decision

- The loop opens a `ToolSession` per ticket. The session also redacts the ticket body, so the loop never hands the original to the model.
- The session sees every raw Stripe response, including those read for policy facts. Injection hidden in metadata therefore counts even though the model never sees it.
- Hooks run on a thread with a deadline. A failed hook denies or withholds, is audited, and marks the ticket as flagged.
- A small SQLite ledger arrives in M3. A row is opened before each refund, and the database allows one open row per charge.
- An unclear refund ends the ticket and leaves its row open.

## Consequences

- After an unclear refund, that charge is blocked until M4 adds reconciliation. That is the safe direction.
- Facts are read before the row is opened, so tickets running at the same time can still slip past a cap. M4's charge lock closes this.
- Python can't interrupt one long regex match, so the deadline alone doesn't stop a slow pattern. Patterns are bounded and input size is limited.
