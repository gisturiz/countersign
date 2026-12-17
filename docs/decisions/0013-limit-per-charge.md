# 0013: The automatic limit counts per charge

**Status:** accepted, 2026-12-17 (M5)

## Context

The limit was checked against each refund alone. Scenario ADV-05, in which a customer asks for a $250 refund in small parts, showed that $100 and $99 could go out without a person. The duplicate rule only catches equal amounts.

## Decision

Compare the limit with everything refunded on the charge, including the new refund.

## Consequences

- After an approved refund above the limit, any further refund on that charge needs approval too.
- Refunds on different charges still count separately. The caps of 2 per ticket and 3 per customer per hour bound those.
