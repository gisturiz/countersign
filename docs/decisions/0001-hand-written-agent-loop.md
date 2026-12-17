# 0001: Hand-written agent loop

**Status:** accepted, 2026-12-17 (M1)

## Context

The point of this project is to show where control sits between a model and a payment action. Agent frameworks provide a loop, but they also hide it.

## Decision

Write the loop ourselves in one file, `agent/loop.py`, behind two small protocols: `ModelProvider` and `ToolExecutor`.

- Any exit other than a valid `finish_ticket` call is an escalation with a reason code.
- `finish_ticket` must be the only call in its turn, so nothing runs alongside the final answer.
- Tool calls have their own limit, because one model response can contain many.
- History is append-only.

## Consequences

- A reviewer can read the whole control flow in one sitting.
- We own retries, limits and provider differences.
- The loop is synchronous. The time limit is checked before every model call and tool call, and passed to the provider as a timeout. It can't interrupt a provider that ignores that timeout.
