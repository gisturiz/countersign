# 0007: A policy file must be complete, not just valid

**Status:** accepted, 2026-12-17 (M3)

## Context

Limits should be editable without code. But a valid file with a rule missing is the dangerous case: it loads cleanly and protects less.

## Decision

- Rule **types** live in Python; their **settings** live in YAML. There is no expression language.
- Startup fails unless the file lists all six invariants and at least one rule of each type.
- `allow` isn't a valid rule outcome, so a rule can only restrict.
- Unknown keys, duplicate keys, wrong types and unsupported currencies are errors. PyYAML would silently keep the last duplicate, so the loader checks for them.
- Every decision records a hash of the policy's meaning. Comments and formatting don't change it.

## Consequences

- To relax a rule, you must change its number, which shows up in review. Deleting it doesn't work.
- A new rule type needs code, and every policy file must then add it.
- Someone who can edit the file can still set a very high limit.
