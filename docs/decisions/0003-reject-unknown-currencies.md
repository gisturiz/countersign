# 0003: Reject unknown currencies

**Status:** accepted, 2026-12-17 (M1)

## Context

Stripe amounts are integers in a currency's minor unit. Getting the number of decimals wrong changes a refund by 100×.

Stripe's documentation is also ambiguous for UGX. It appears in the zero-decimal list, while the special-case table says 5 UGX is sent as `500`.

## Decision

- Copy Stripe's published currency list and reject anything else, rather than assuming two decimals.
- Treat UGX and ISK as two-decimal amounts that must be a multiple of 100, following the special-case table.
- Never convert between currencies.

## Consequences

- A currency Stripe adds later fails loudly until it is added here.
- Currencies missing from that page, such as three-decimal KWD, are unsupported.
