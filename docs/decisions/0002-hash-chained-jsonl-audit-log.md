# 0002: Hash-chained JSONL audit log

**Status:** accepted, 2026-12-17 (M1)

## Context

Every proposal, decision and result needs a record that people can read and whose alteration can be detected. It must survive crashes and concurrent processes.

## Decision

One JSON object per line. Each record includes the previous record's hash and its own SHA-256.

- Writes hold a file lock from reading the last record to `fsync`.
- A failed write is rolled back, and the caller gets an error and must stop.
- Verification compares exact bytes, so duplicate keys and reformatting are also caught.
- API keys are masked before hashing.
- Until redaction exists (M3), ticket text isn't logged and tool arguments are logged only as a hash.

Mutable state such as approvals will use SQLite in M4.

## Consequences

- Editing, removing or reordering records in the middle is detected.
- Cutting records off the end, or rebuilding the whole chain, is detected **only** against a head hash stored elsewhere.
- A damaged last record blocks new writes until someone investigates. That is deliberate.
- File locking uses `fcntl`, so macOS and Linux only, on a local disk.
