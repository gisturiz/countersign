# 0009: Claude provider settings

**Status:** accepted, 2026-12-17 (M3)

## Context

Claude Opus 5.5 always thinks, rejects forced tool choice and sampling settings, and ties its thinking blocks to the exact conversation that produced them.

## Decision

- Use the official SDK, with `medium` effort set explicitly and strict tool schemas. The gateway still validates every argument.
- Replay the model's own content blocks unchanged. History is append-only.
- Cache tools and system prompt, then the conversation so far.
- Retry in our own code, within the ticket's deadline, instead of using the SDK's retries.
- Reject an answer from any model other than the one requested.
- **Leave refusal fallbacks off.** Anthropic can rerun a refused request on another model. Here a refusal escalates to a human, and evals must measure one known model.

## Consequences

- A false-positive refusal costs a human some time. If evals show this is common, revisit fallbacks.
- A conversation can't move to another provider partway through.
- The first full ticket used 3 model calls, 5 tool calls and about $0.03 at $4 input, $20 output, $5 cache write and $0.20 cache read per million tokens.
