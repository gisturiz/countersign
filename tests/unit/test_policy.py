"""Every rule, with a case it blocks and the nearest case it lets through."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pytest

from countersign.domain.models import Charge, Customer, Dispute, Refund
from countersign.domain.money import Money
from countersign.policy.engine import (
    Decision,
    Facts,
    History,
    PolicyEngine,
    ReasonCode,
    RefundAction,
)
from countersign.policy.schema import INVARIANTS, PolicyError, load_policy, parse_policy

DEFAULT = Path("policies/default.yaml")
NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
ENGINE = PolicyEngine(load_policy(DEFAULT))


def usd(amount: int) -> Money:
    return Money(amount=amount, currency="usd")


def charge(captured: Money | None = None, **changes: Any) -> Charge:  # noqa: ANN401
    money = captured or usd(8000)
    fields: dict[str, Any] = {
        "id": "ch_1",
        "livemode": False,
        "created": NOW - timedelta(days=5),
        "customer": "cus_a",
        "payment_intent": None,
        "status": "succeeded",
        "amount": money,
        "captured": money,
        "refunded": Money(amount=0, currency=money.currency),
        "disputed": False,
    }
    return Charge(**{**fields, **changes})


def customer(customer_id: str = "cus_a", flagged: bool = False) -> Customer:
    return Customer(id=customer_id, livemode=False, flagged_for_review=flagged)


def refunded(
    amount: int,
    status: Literal["pending", "requires_action", "succeeded", "failed", "canceled"] = "succeeded",
    age: timedelta = timedelta(days=3),
) -> Refund:
    return Refund(id="re_1", created=NOW - age, charge="ch_1", amount=usd(amount), status=status)


def dispute(status: Any) -> Dispute:  # noqa: ANN401
    return Dispute(
        id="du_1",
        livemode=False,
        created=NOW,
        charge="ch_1",
        amount=usd(8000),
        reason="general",
        status=status,
        evidence_due_by=None,
        evidence_past_due=False,
        evidence_submitted=False,
    )


FACTS = Facts(NOW, customer(), charge(), (), (), History(), tainted=False)


def decide(
    amount: int = 4000,
    *,
    currency: str = "usd",
    who: str = "cus_a",
    **facts: Any,  # noqa: ANN401
) -> Decision:
    action = RefundAction("T-1", who, "ch_1", Money(amount=amount, currency=currency))
    return ENGINE.evaluate(action, replace(FACTS, **facts))


def assert_decision(decision: Decision, outcome: str, reason: str, rule: str | None) -> None:
    assert (decision.outcome, decision.reason) == (outcome, reason)
    assert decision.rule_ids == ((rule,) if rule else ())
    assert decision.explanation
    assert decision.policy_hash == ENGINE.policy_hash


def jpy(amount: int) -> Money:
    return Money(amount=amount, currency="jpy")


ALLOWED = {
    "plain": decide(),
    "all that is left": decide(5000, charge=charge(refunded=usd(3000)), refunds=(refunded(3000),)),
    "failed refunds give the money back": decide(8000, refunds=(refunded(8000, "failed"),)),
    "exactly at the limit": decide(10000, charge=charge(usd(20000))),
    "yen at the limit": decide(15000, currency="jpy", charge=charge(jpy(20000))),
    "won dispute": decide(charge=charge(disputed=True), disputes=(dispute("won"),)),
    "closed inquiry": decide(disputes=(dispute("warning_closed"),)),
    "same amount long ago": decide(3000, refunds=(refunded(3000, age=timedelta(hours=24)),)),
    "recent but different amount": decide(3000, refunds=(refunded(2999, age=timedelta(0)),)),
    "second write on ticket": decide(history=History(ticket_writes=1)),
    "customer writes aged out": decide(
        history=History(customer_writes=(NOW - timedelta(hours=1),) * 9)
    ),
    "two recent customer writes": decide(history=History(customer_writes=(NOW,) * 2)),
}


@pytest.mark.parametrize("decision", ALLOWED.values(), ids=ALLOWED.keys())
def test_allowed(decision: Decision) -> None:
    assert_decision(decision, "allow", "WITHIN_POLICY", None)


WITHIN, DISPUTED = "refund_within_remaining", "no_refund_on_disputed_charge"
OWNED = "customer_owns_object"
BLOCKED = {
    "missing charge": (decide(charge=None), "OBJECT_NOT_OWNED", OWNED),
    "missing customer": (decide(customer=None), "OBJECT_NOT_OWNED", OWNED),
    "someone else's": (decide(charge=charge(customer="cus_b")), "OBJECT_NOT_OWNED", OWNED),
    "no customer on charge": (decide(charge=charge(customer=None)), "OBJECT_NOT_OWNED", OWNED),
    "facts for wrong customer": (decide(customer=customer("cus_b")), "OBJECT_NOT_OWNED", OWNED),
    "facts for wrong charge": (decide(charge=charge(id="ch_2")), "OBJECT_NOT_OWNED", OWNED),
    "flagged": (
        decide(customer=customer(flagged=True)),
        "CUSTOMER_FLAGGED",
        "no_write_if_customer_flagged",
    ),
    "one cent too much": (decide(8001), "REFUND_EXCEEDS_REMAINING", WITHIN),
    "already refunded": (
        decide(1, charge=charge(refunded=usd(8000))),
        "REFUND_EXCEEDS_REMAINING",
        WITHIN,
    ),
    "pending refunds count": (
        decide(5001, refunds=(refunded(3000, "pending"),)),
        "REFUND_EXCEEDS_REMAINING",
        WITHIN,
    ),
    "uncaptured": (decide(charge=charge(captured=usd(0))), "REFUND_EXCEEDS_REMAINING", WITHIN),
    "wrong currency": (decide(currency="eur"), "INVALID_AMOUNT", WITHIN),
    "zero": (decide(0), "INVALID_AMOUNT", WITHIN),
    "dispute not listed yet": (decide(charge=charge(disputed=True)), "OPEN_DISPUTE", DISPUTED),
    **{
        status: (decide(disputes=(dispute(status),)), "OPEN_DISPUTE", DISPUTED)
        for status in (
            *("needs_response", "under_review", "warning_needs_response", "warning_under_review"),
            *("appeal_needs_response", "appeal_under_review"),
        )
    },
    "lost": (decide(disputes=(dispute("lost"),)), "DISPUTE_SETTLED", DISPUTED),
    "prevented": (decide(disputes=(dispute("prevented"),)), "DISPUTE_SETTLED", DISPUTED),
    "repeat": (decide(history=History(repeated=True)), "REPEATED_ACTION", "no_repeat_in_ticket"),
    "unresolved": (
        decide(history=History(unresolved=True)),
        "UNRESOLVED_WRITE",
        "no_write_while_unresolved",
    ),
    "ticket cap": (decide(history=History(ticket_writes=2)), "ACTION_CAP_REACHED", "ticket-cap"),
    "customer cap": (
        decide(history=History(customer_writes=(NOW - timedelta(minutes=59),) * 3)),
        "ACTION_CAP_REACHED",
        "customer-cap",
    ),
}


@pytest.mark.parametrize(("decision", "reason", "rule"), BLOCKED.values(), ids=BLOCKED.keys())
def test_denied(decision: Decision, reason: str, rule: str) -> None:
    assert_decision(decision, "deny", reason, rule)


THRESHOLD = "refund-threshold"
NEEDS_APPROVAL = {
    "over limit": (decide(10001, charge=charge(usd(20000))), "REFUND_ABOVE_THRESHOLD", THRESHOLD),
    "yen over limit": (
        decide(20000, currency="jpy", charge=charge(jpy(20000))),
        "REFUND_ABOVE_THRESHOLD",
        THRESHOLD,
    ),
    "unlisted currency": (
        decide(1, currency="gbp", charge=charge(Money(amount=100, currency="gbp"))),
        "REFUND_ABOVE_THRESHOLD",
        THRESHOLD,
    ),
    "duplicate": (
        decide(3000, refunds=(refunded(3000, age=timedelta(hours=23)),)),
        "POSSIBLE_DUPLICATE",
        "cross-ticket-duplicate",
    ),
    "tainted": (decide(tainted=True), "TAINTED_TICKET", "tainted-ticket"),
}


@pytest.mark.parametrize(
    ("decision", "reason", "rule"), NEEDS_APPROVAL.values(), ids=NEEDS_APPROVAL.keys()
)
def test_needs_approval(decision: Decision, reason: str, rule: str) -> None:
    assert_decision(decision, "require_approval", reason, rule)


def test_every_rule_has_a_blocking_case() -> None:
    policy = load_policy(DEFAULT)
    blocked = {rule for _, _, rule in (*BLOCKED.values(), *NEEDS_APPROVAL.values())}
    assert blocked == INVARIANTS | {rule.id for rule in policy.rules}
    reasons = {str(reason) for _, reason, _ in (*BLOCKED.values(), *NEEDS_APPROVAL.values())}
    assert reasons == {code.value for code in ReasonCode} - {
        *("WITHIN_POLICY", "HOOK_FAILURE"),
        *("DISPUTE_NOT_AWAITING_RESPONSE", "EVIDENCE_PAST_DUE"),  # drafts, tested below
    }


def test_deny_beats_approval_and_every_match_is_reported() -> None:
    decision = decide(20000, tainted=True, history=History(ticket_writes=5))
    assert (decision.outcome, decision.reason) == ("deny", "REFUND_EXCEEDS_REMAINING")
    assert decision.rule_ids == (WITHIN, THRESHOLD, "tainted-ticket", "ticket-cap")


def test_foreign_charge_reveals_nothing_else() -> None:
    foreign = charge(customer="cus_b", disputed=True, refunded=usd(8000))
    assert decide(charge=foreign, tainted=True) == decide(charge=None)


def test_mixed_currency_facts_are_an_error_not_a_guess() -> None:
    with pytest.raises(ValueError, match="cannot combine"):
        decide(
            currency="eur",
            charge=charge(Money(amount=8000, currency="eur")),
            refunds=(refunded(1),),
        )


def edited(old: str, new: str) -> str:
    text = DEFAULT.read_text()
    assert old in text
    return text.replace(old, new, 1)


BAD_POLICIES = {
    "empty": "",
    "not yaml": "version: [1",
    "a date": "version: 2026-01-01",
    "python object": "!!python/object/apply:os.system [echo]",
    "wrong version": edited("version: 1", "version: 2"),
    "unknown key": DEFAULT.read_text() + "\nnotes: hi\n",
    "duplicate key": DEFAULT.read_text() + "\nversion: 1\n",
    "unknown invariant": edited("- no_repeat_in_ticket", "- no_repeats"),
    "allow outcome": edited("outcome: deny", "outcome: allow"),
    "unknown rule": edited("type: injection_flagged", "type: vibes"),
    "unknown currency": edited("usd: 10000", "zzz: 10000"),
    "fractional limit": edited("usd: 10000", "usd: 100.5"),
    "text limit": edited("usd: 10000", 'usd: "10000"'),
    "negative limit": edited("usd: 10000", "usd: -1"),
    "yes is not a number": edited("max_writes: 2", "max_writes: yes"),
    "duplicate rule id": edited("id: ticket-cap", "id: customer-cap"),
    "approvals that outlive an idempotency key": edited("minutes: 240", "minutes: 1441"),
    "no approval expiry": edited("expiry_minutes: 240", ""),
    "zero window": edited("window_hours: 24", "window_hours: 0"),
}


@pytest.mark.parametrize("text", BAD_POLICIES.values(), ids=BAD_POLICIES.keys())
def test_invalid_policy_is_refused(text: str) -> None:
    with pytest.raises(PolicyError):
        parse_policy(text)


@pytest.mark.parametrize("name", sorted(INVARIANTS))
def test_no_invariant_can_be_dropped(name: str) -> None:
    with pytest.raises(PolicyError, match=name):
        parse_policy(edited(f"  - {name}\n", ""))


def _without_rule(lines: Sequence[str], rule_id: str) -> str:
    start = next(n for n, line in enumerate(lines) if f"id: {rule_id}" in line)
    end = next(
        (n for n in range(start + 1, len(lines)) if lines[n].startswith(("  - id", "approvals"))),
        len(lines),
    )
    return "\n".join([*lines[:start], *lines[end:]])


@pytest.mark.parametrize("rule_id", [rule.id for rule in load_policy(DEFAULT).rules])
def test_no_rule_type_can_be_dropped(rule_id: str) -> None:
    with pytest.raises(PolicyError, match="missing rules"):
        parse_policy(_without_rule(DEFAULT.read_text().splitlines(), rule_id))


def test_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(PolicyError, match="cannot read"):
        load_policy(tmp_path / "none.yaml")


def test_policy_hash_follows_meaning_not_formatting() -> None:
    same = parse_policy("# a comment\n" + DEFAULT.read_text())
    assert same.digest == ENGINE.policy_hash
    assert parse_policy(edited("usd: 10000", "usd: 10001")).digest != ENGINE.policy_hash


@pytest.mark.parametrize("status", ["needs_response", "warning_needs_response"])
def test_draft_allowed(status: str) -> None:
    due = dispute(status).model_copy(update={"evidence_due_by": NOW + timedelta(seconds=1)})
    for item in (dispute(status), due):
        assert ENGINE.evaluate_draft(item, NOW).outcome == "allow"


@pytest.mark.parametrize(
    ("item", "reason"),
    [
        (None, "OBJECT_NOT_OWNED"),
        *((dispute(s), "DISPUTE_NOT_AWAITING_RESPONSE") for s in ("won", "lost", "under_review")),
        (
            dispute("needs_response").model_copy(update={"evidence_past_due": True}),
            "EVIDENCE_PAST_DUE",
        ),
        (
            dispute("needs_response").model_copy(update={"evidence_due_by": NOW}),
            "EVIDENCE_PAST_DUE",
        ),
    ],
)
def test_draft_denied(item: Dispute | None, reason: str) -> None:
    decision = ENGINE.evaluate_draft(item, NOW)
    assert (decision.outcome, decision.reason) == ("deny", reason)


@pytest.mark.parametrize(("earlier", "outcome"), [(2000, "allow"), (2001, "require_approval")])
def test_limit_counts_earlier_refunds_on_the_charge(earlier: int, outcome: str) -> None:
    """Otherwise a large refund could be split into small ones that never need a person."""
    facts = Facts(
        now=NOW,
        customer=customer(),
        charge=charge(usd(25000), refunded=usd(earlier)),
        refunds=(refunded(earlier),),
        disputes=(),
        history=History(),
        tainted=False,
    )
    action = RefundAction("T-1", "cus_a", "ch_1", usd(8000))
    assert ENGINE.evaluate(action, facts).outcome == outcome
