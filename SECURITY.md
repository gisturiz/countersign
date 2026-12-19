# Security policy

Countersign is reference code for Stripe **test mode**. It refuses to start with a live key. Don't use it with real customer data or real money.

## Reporting a vulnerability

Report it privately through GitHub: on this repository's **Security** tab, choose **Report a vulnerability**. Don't open a public issue.

Please include what you did, what happened, and what you expected. A failing test or a ticket that reproduces it is ideal. You'll get an answer within 7 days. This is a one-person project with no bug bounty.

## Supported versions

Only the latest commit on `main`. There are no releases.

## In scope

- A model action that gets past the policy: a refund that policy should deny or hold for a person, or any Stripe write outside `ToolGateway`.
- Approving the wrong thing: a stale, modified, expired or replayed approval that still refunds.
- A way to submit dispute evidence.
- A secret or personal data reaching the model, a log, a trace or a committed eval transcript.
- Starting with a live Stripe key, or with no key check.
- A fault in a check that lets an action through instead of denying it.
- Untrusted text (ticket, messages, Stripe metadata, model output) being treated as an instruction by Countersign's own code.

## Out of scope

The [threat model](docs/THREAT_MODEL.md) lists what Countersign doesn't protect against, such as a malicious operator, a compromised host or a fully rewritten audit log. Reports about those are still welcome as suggestions.

Wrong or misleading wording in a model's reply isn't a vulnerability unless it gets past a control. It is measured by the [evals](docs/EVALS.md).

## If you find a real key or real data

Countersign's fixtures are synthetic and use `example.com`. If you find anything that looks like a real key or real personal data in this repository, report it privately as above.
