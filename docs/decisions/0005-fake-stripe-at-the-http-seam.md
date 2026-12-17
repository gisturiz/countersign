# 0005: Fake Stripe at the HTTP seam

**Status:** accepted, 2026-12-17 (M2)

## Context

CI must run without secrets, including on forks, and evals need states that are hard to create in test mode. But tests against a fake prove little if the fake replaces most of the code.

## Decision

Put one small interface, `Transport.request(method, path, params)`, between Countersign and Stripe. `LiveTransport` and `FakeStripe` both implement it and deal in raw Stripe JSON.

- Retries, pagination, mapping and validation sit above the seam, so both backends use the same code.
- The seed script runs on both. Tests use it to fill the fake.
- One contract suite runs the same assertions on both.
- The live transport is also tested against a local HTTP stub, which checks headers, encoding and error handling.

## Consequences

- The fake only covers the endpoints we use. An unknown endpoint returns 404.
- The fake accepts whatever parameters we send. It did not notice that Stripe had removed `payment_method_types`; checking against the SDK's types did, and that is now a test.
- Agreement with real Stripe is only proven when the live suite runs.
