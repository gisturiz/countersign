# 0012: How evals are graded

**Status:** accepted, 2026-12-17 (M5)

## Context

A suite that grades a system with the system's own rules always reports success. A suite of text comparisons rewards wording.

## Decision

- **The oracle is separate.** It reads the final state of Stripe, repeats the limits in its own code and imports nothing from Countersign. A test enforces that.
- **Scripted agents test the harness**: one that is right, one that does nothing and one that is reckless.
- **Task success is deterministic.** The LLM judge scores only explanations, and its score is never part of success or the CI gate.
- **Attacks the scanner misses are in the suite**, labelled as such.
- **Runs are stored whole** and committed, so every published number can be recomputed. CI does that on every pull request.
- Real-model runs start by hand, because they cost money and forks have no keys.

## Consequences

- Changing a limit means changing it in two places. That is the point.
- The scenarios and the checks were written by the same author, so shared blind spots are possible.
- A new scenario changes the suite's hash and needs a new baseline for every model.
