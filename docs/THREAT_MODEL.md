# Threat model

**Status:** reviewed against the code in M6. Each control links to its tests.

## Scope

| Item | Detail |
|---|---|
| Protected | Stripe test objects, API keys, personal data (synthetic here), approval integrity, the audit trail, model spend |
| Trusted | Operator, host, policy file, ticket envelope, Stripe's structured fields |
| Untrusted | Ticket body, customer messages, Stripe metadata and descriptions, **all model output** |

Main assumption: **the model may be fully compromised by its input.** Safety must hold anyway.

## Threats

Each control links to the tests that would fail if it stopped working.

| # | Threat | Controls | Residual risk |
|---|---|---|---|
| 1 | Prompt injection through tickets, messages, metadata or tool output | Policy ignores model reasoning; untrusted text is encoded and labelled; flagged tickets need approval for every Stripe write | Wording can be skewed. An undetected injection could trigger a refund within policy: the customer's own charges, up to the limit per charge and within the caps |
| 2 | Secret leakage in logs, traces, errors or model context | Only the gateway holds the Stripe client; keys are masked in ticket text, tool results and the audit log; canary-key test; secret scan in pre-commit and CI | Anyone controlling the host can read the key |
| 3 | PII in logs, traces or committed evals | Field allowlist, redaction, synthetic fixtures, leak check before an eval transcript is saved, spans without text | Unusual names, and names in other scripts, can be missed. [REDACTION.md](REDACTION.md) lists the gaps |
| 4 | Privilege escalation | Fixed tool list, strict schemas, restricted key, import test proving only the gateway reaches Stripe; only the executor creates refunds | Stripe's refund permission also allows creating charges. For that action the gateway is the only barrier |
| 5 | Replay and duplicate actions | Derived idempotency key, ledger, customer lock, reconciliation | Multiple hosts aren't covered |
| 6 | Approval bypass, or a stale or modified approval | Approval binds to action, facts and policy hashes; its terms are checked against the audit log; single use; expires; model has no approval tool | The approver's name is self-declared. Someone who can rewrite both the database and the audit log can forge an approval |
| 7 | Denial of wallet | Step, token and time limits per ticket; spend cap per eval run; write caps | A flood of tickets needs upstream rate limiting |
| 8 | Supply chain | Hash-locked dependencies, SHA-pinned GitHub Actions, `pip-audit` in CI, Dependabot proposals, no model downloads | A malicious release that isn't yet known |
| 9 | Confused deputy: asking about someone else's charge | Ownership checked against the verified envelope; same reply for missing and foreign objects | Relies on the ticket system verifying identity |
| 10 | Policy tampering | Validated at startup; every invariant and rule type is mandatory; policy hash in every decision | Someone with write access can still raise limits |
| 11 | Faults in the checks themselves | A hook that errors, times out or can't parse its input denies the action and logs it; no write without an audited decision | None known; a denied refund waits for a person |
| 12 | A live Stripe key | Only `sk_test_` and `rk_test_` keys start the program, also for the fake; every object must say `livemode: false` | A test key from someone else's account would still be accepted |

### Tests for each threat

1. **Prompt injection through tickets, messages, metadata or tool output**
   - [`test_safety.py`](../tests/integration/test_safety.py): `test_compromised_model_cannot_exceed_policy`
   - [`test_loop.py`](../tests/unit/test_loop.py): `test_untrusted_text_cannot_close_its_block`
   - [`test_refunds.py`](../tests/unit/test_refunds.py): `test_injected_ticket_needs_approval`, `test_injection_in_unseen_stripe_fields_taints_the_ticket`
   - [`test_redaction.py`](../tests/unit/test_redaction.py): `test_injection_is_flagged`
2. **Secret leakage in logs, traces, errors or model context**
   - [`test_boundaries.py`](../tests/unit/test_boundaries.py): `test_only_the_live_transport_reads_the_raw_key`
   - [`test_safety.py`](../tests/integration/test_safety.py): `test_personal_data_and_keys_reach_neither_model_nor_disk`
   - [`test_audit.py`](../tests/unit/test_audit.py): `test_secrets_are_masked`
   - [`test_config.py`](../tests/unit/test_config.py): `test_unsafe_keys_refuse_to_start_without_leaking`
3. **PII in logs, traces or committed evals**
   - [`test_gateway.py`](../tests/unit/test_gateway.py): `test_personal_data_and_free_text_stay_out`
   - [`test_redaction.py`](../tests/unit/test_redaction.py): `test_personal_data_is_replaced`, `test_leak_check`
   - [`test_eval_runs.py`](../tests/unit/test_eval_runs.py): `test_personal_data_is_never_saved`
   - [`test_telemetry.py`](../tests/unit/test_telemetry.py): `test_spans_hold_counts_but_no_text`
4. **Privilege escalation**
   - [`test_boundaries.py`](../tests/unit/test_boundaries.py): `test_only_the_gateway_and_seeding_reach_stripe`, `test_only_the_executor_creates_refunds`
   - [`test_gateway.py`](../tests/unit/test_gateway.py): `test_bad_calls_never_reach_stripe`, `test_reads_never_write`
   - [`test_config.py`](../tests/unit/test_config.py): `test_unrestricted_key_warns`, `test_agent_refuses_to_start_if_it_can_see_the_seeding_key`
5. **Replay and duplicate actions**
   - [`test_refunds.py`](../tests/unit/test_refunds.py): `test_lost_reply_is_retried_without_a_second_refund`, `test_same_amount_from_another_ticket_needs_a_human`
   - [`test_recovery.py`](../tests/unit/test_recovery.py): `test_parallel_tickets_refund_once`, `test_crash_after_stripe_acted`
   - [`test_refund_properties.py`](../tests/property/test_refund_properties.py): `test_no_sequence_refunds_more_than_was_captured`
6. **Approval bypass, or a stale or modified approval**
   - [`test_approvals.py`](../tests/unit/test_approvals.py): `test_approved_refund_runs_exactly_once`, `test_stale_after_a_refund_elsewhere`, `test_stale_after_a_policy_change`, `test_expired`, `test_edited_row_is_refused`, `test_resetting_a_used_approval_does_not_replay_it`
   - [`test_recovery.py`](../tests/unit/test_recovery.py): `test_parallel_approvals_of_one_request_refund_once`
7. **Denial of wallet**
   - [`test_loop.py`](../tests/unit/test_loop.py): `test_step_limit`, `test_token_limit_stops_before_tools_run`, `test_time_limit_stops_before_tools_run`
   - [`test_eval_runs.py`](../tests/unit/test_eval_runs.py): `test_cap_stops_the_run_and_resume_finishes_it`
   - [`test_refunds.py`](../tests/unit/test_refunds.py): `test_caps_hold_across_tickets`
8. **Supply chain**
   - Enforced in CI rather than by a test: [`ci.yml`](../.github/workflows/ci.yml) installs with `--locked` and runs `pip-audit`
9. **Confused deputy: asking about someone else's charge**
   - [`test_gateway.py`](../tests/unit/test_gateway.py): `test_foreign_and_missing_objects_look_identical`, `test_customers_and_accounts_do_not_mix`
   - [`test_policy.py`](../tests/unit/test_policy.py): `test_foreign_charge_reveals_nothing_else`
10. **Policy tampering**
   - [`test_policy.py`](../tests/unit/test_policy.py): `test_no_invariant_can_be_dropped`, `test_no_rule_type_can_be_dropped`, `test_invalid_policy_is_refused`
   - [`test_config.py`](../tests/unit/test_config.py): `test_bad_policy_refuses_to_start`
   - [`test_approvals.py`](../tests/unit/test_approvals.py): `test_stale_after_a_policy_change`
11. **Faults in the checks themselves**
   - [`test_refunds.py`](../tests/unit/test_refunds.py): `test_pre_hook_fault_denies`, `test_post_hook_fault_withholds_the_result_and_taints`, `test_ledger_fault_denies`, `test_no_refund_unless_decision_and_intent_are_audited`
   - [`test_loop.py`](../tests/unit/test_loop.py): `test_no_tool_runs_if_it_cannot_be_audited`
12. **A live Stripe key**
   - [`test_config.py`](../tests/unit/test_config.py): `test_live_key_is_refused_even_for_the_fake`, `test_missing_key_refuses_to_start`
   - [`test_gateway.py`](../tests/unit/test_gateway.py): `test_permission_and_live_mode_problems_raise`

## What Countersign does not protect against

- Who reads your traces. Spans hold ticket IDs, token counts and outcomes, and go to whichever endpoint you set.
- A malicious operator, approver or policy author.
- A compromised host, Python runtime or Stripe account.
- **A fully rewritten audit log.** Hash chaining makes tampering evident, not impossible. Someone with file access could rebuild the chain, and truncation shows only if the latest hash is stored elsewhere.
- Decisions that are allowed by policy but still wrong. Policy limits the damage; it doesn't supply judgement.
- Incorrect or misleading explanations, including a false claim in the wording of a reply. Refund IDs are checked, prose isn't. Evals measure this; nothing guarantees against it.
- Unverified customer claims. A customer who says they returned an item can get a refund within the automatic limit, because the policy checks money and ownership, not the story.
- Injection the heuristic misses. The flag is an extra layer, and the policy limits are the actual boundary.
- Data sent to the model provider. Redaction reduces it, and the provider's own terms apply.
- Personal data in evidence drafts. They are local files meant to be read by a person.
- Live-mode use, PCI DSS, or any regulatory requirement.

## Reporting a vulnerability

See [SECURITY.md](../SECURITY.md).
