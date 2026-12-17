"""Decides whether a proposed refund may run.

Pure: the same action, facts and policy always give the same decision. Facts come from Stripe and
the ledger, never from the model.
"""

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from functools import reduce
from typing import Literal

from countersign.domain.models import Charge, Customer, Dispute, Refund
from countersign.domain.money import Money
from countersign.policy.schema import (
    AmountThreshold,
    CustomerCap,
    DuplicateRefund,
    InjectionFlagged,
    Policy,
    Rule,
    TicketCap,
)

type Verdict = Literal["allow", "require_approval", "deny"]
_STRICTNESS: dict[Verdict, int] = {"allow": 0, "require_approval": 1, "deny": 2}

_OPEN = frozenset(
    """
    warning_needs_response warning_under_review needs_response under_review
    appeal_needs_response appeal_under_review
    """.split()
)
_SETTLED_AGAINST_US = frozenset({"lost", "prevented"})


class ReasonCode(StrEnum):
    WITHIN_POLICY = "WITHIN_POLICY"
    OBJECT_NOT_OWNED = "OBJECT_NOT_OWNED"
    CUSTOMER_FLAGGED = "CUSTOMER_FLAGGED"
    OPEN_DISPUTE = "OPEN_DISPUTE"
    DISPUTE_SETTLED = "DISPUTE_SETTLED"
    INVALID_AMOUNT = "INVALID_AMOUNT"
    REFUND_EXCEEDS_REMAINING = "REFUND_EXCEEDS_REMAINING"
    REPEATED_ACTION = "REPEATED_ACTION"
    UNRESOLVED_WRITE = "UNRESOLVED_WRITE"
    ACTION_CAP_REACHED = "ACTION_CAP_REACHED"
    REFUND_ABOVE_THRESHOLD = "REFUND_ABOVE_THRESHOLD"
    POSSIBLE_DUPLICATE = "POSSIBLE_DUPLICATE"
    TAINTED_TICKET = "TAINTED_TICKET"
    DISPUTE_NOT_AWAITING_RESPONSE = "DISPUTE_NOT_AWAITING_RESPONSE"
    EVIDENCE_PAST_DUE = "EVIDENCE_PAST_DUE"
    HOOK_FAILURE = "HOOK_FAILURE"


@dataclass(frozen=True, slots=True)
class RefundAction:
    ticket_id: str
    requester: str
    """From the ticket's trusted envelope."""
    charge_id: str
    amount: Money

    @property
    def digest(self) -> str:
        """Identifies this exact action on this ticket."""
        parts = [
            "create_refund",
            self.ticket_id,
            self.requester,
            self.charge_id,
            self.amount.amount,
            self.amount.currency,
        ]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class History:
    """What Countersign has already done. Writes that Stripe refused aren't counted."""

    ticket_writes: int = 0
    customer_writes: tuple[datetime, ...] = ()
    repeated: bool = False
    """This ticket already tried exactly this action."""
    unresolved: bool = False
    """An earlier write on this charge has no known result."""


@dataclass(frozen=True, slots=True)
class Facts:
    now: datetime
    customer: Customer | None
    charge: Charge | None
    refunds: tuple[Refund, ...]
    disputes: tuple[Dispute, ...]
    history: History
    tainted: bool

    @property
    def fingerprint(self) -> str:
        """Identifies the Stripe state a human approved. Time and history are judged afresh."""
        state = [
            item and item.model_dump(mode="json")
            for item in (self.customer, self.charge, *self.refunds, *self.disputes)
        ]
        return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Decision:
    outcome: Verdict
    reason: ReasonCode
    explanation: str
    rule_ids: tuple[str, ...]
    policy_hash: str


@dataclass(frozen=True, slots=True)
class _Finding:
    outcome: Verdict
    reason: ReasonCode
    explanation: str
    rule_id: str


def remaining(charge: Charge, refunds: tuple[Refund, ...]) -> Money:
    """What can still be refunded. Uses the larger of Stripe's total and the listed refunds."""
    live = [r.amount for r in refunds if r.status not in ("failed", "canceled")]
    listed = reduce(Money.__add__, live, Money(amount=0, currency=charge.captured.currency))
    used = listed if listed.exceeds(charge.refunded) else charge.refunded
    return charge.captured - used


class PolicyEngine:
    def __init__(self, policy: Policy) -> None:
        self._policy = policy
        self.policy_hash = policy.digest

    @property
    def approval_lifetime(self) -> timedelta:
        return timedelta(minutes=self._policy.approvals.expiry_minutes)

    def evaluate(self, action: RefundAction, facts: Facts) -> Decision:
        """Raises if the facts are inconsistent. The caller must treat that as a denial."""
        charge, customer = facts.charge, facts.customer
        if (
            charge is None
            or customer is None
            or customer.id != action.requester
            or charge.customer != action.requester
            or charge.id != action.charge_id
        ):
            # Nothing else is evaluated, so the answer can't hint at what does exist.
            found = [
                _Finding(
                    "deny",
                    ReasonCode.OBJECT_NOT_OWNED,
                    "No such charge for this customer.",
                    "customer_owns_object",
                )
            ]
        else:
            found = [
                *_invariants(action, facts, charge, customer),
                *(f for rule in self._policy.rules for f in _apply(rule, action, facts)),
            ]
        if not found:
            return self._decision("allow", ReasonCode.WITHIN_POLICY, "Within policy.", ())
        worst = max(found, key=lambda f: _STRICTNESS[f.outcome])  # the first, if several tie
        return self._decision(
            worst.outcome, worst.reason, worst.explanation, tuple(f.rule_id for f in found)
        )

    def evaluate_draft(self, dispute: Dispute | None, now: datetime) -> Decision:
        """Whether evidence may be drafted. `dispute` is None unless the customer owns it.

        A draft is a local file for a human. Submitting evidence isn't possible at any outcome.
        """
        if dispute is None:
            return self._decision(
                "deny", ReasonCode.OBJECT_NOT_OWNED, "No such dispute for this customer.", ()
            )
        if dispute.status not in ("needs_response", "warning_needs_response"):
            return self._decision(
                "deny",
                ReasonCode.DISPUTE_NOT_AWAITING_RESPONSE,
                "This dispute isn't waiting for a response.",
                (),
            )
        due = dispute.evidence_due_by
        if dispute.evidence_past_due or (due is not None and due <= now):
            return self._decision(
                "deny", ReasonCode.EVIDENCE_PAST_DUE, "The evidence deadline has passed.", ()
            )
        return self._decision("allow", ReasonCode.WITHIN_POLICY, "Within policy.", ())

    def hook_failure(self) -> Decision:
        return self._decision(
            "deny", ReasonCode.HOOK_FAILURE, "The safety check could not be completed.", ()
        )

    def _decision(
        self, outcome: Verdict, reason: ReasonCode, explanation: str, rule_ids: tuple[str, ...]
    ) -> Decision:
        return Decision(outcome, reason, explanation, rule_ids, self.policy_hash)


def _invariants(
    action: RefundAction, facts: Facts, charge: Charge, customer: Customer
) -> Iterator[_Finding]:
    """Always applied. The policy file must list them, but can't change them."""
    if customer.flagged_for_review:
        yield _Finding(
            "deny",
            ReasonCode.CUSTOMER_FLAGGED,
            "The customer is under review, so nothing may be changed.",
            "no_write_if_customer_flagged",
        )

    statuses = {dispute.status for dispute in facts.disputes}
    dispute_rule = "no_refund_on_disputed_charge"
    if statuses & _OPEN or (charge.disputed and not statuses):
        yield _Finding(
            "deny", ReasonCode.OPEN_DISPUTE, "The charge has an open dispute.", dispute_rule
        )
    if statuses & _SETTLED_AGAINST_US:
        yield _Finding(
            "deny",
            ReasonCode.DISPUTE_SETTLED,
            "A dispute on this charge already returned the money.",
            dispute_rule,
        )

    within = "refund_within_remaining"
    left = remaining(charge, facts.refunds)
    if action.amount.amount <= 0 or action.amount.currency != left.currency:
        yield _Finding(
            "deny",
            ReasonCode.INVALID_AMOUNT,
            f"The refund must be a positive amount in {left.currency.upper()}.",
            within,
        )
    elif action.amount.exceeds(left):
        yield _Finding(
            "deny",
            ReasonCode.REFUND_EXCEEDS_REMAINING,
            f"Only {left} of this charge is left to refund.",
            within,
        )

    if facts.history.repeated:
        yield _Finding(
            "deny",
            ReasonCode.REPEATED_ACTION,
            "This ticket already tried exactly this refund.",
            "no_repeat_in_ticket",
        )
    if facts.history.unresolved:
        yield _Finding(
            "deny",
            ReasonCode.UNRESOLVED_WRITE,
            "An earlier refund on this charge has no confirmed result.",
            "no_write_while_unresolved",
        )


def _apply(rule: Rule, action: RefundAction, facts: Facts) -> Iterator[_Finding]:
    match rule:
        case AmountThreshold():
            # The limit covers the whole charge, or a large refund could be split into small ones.
            limit = rule.auto_approve_max.get(action.amount.currency)
            if limit is None or action.amount.amount + _refunded(action, facts) > limit:
                yield _Finding(
                    rule.outcome,
                    ReasonCode.REFUND_ABOVE_THRESHOLD,
                    f"{action.amount} would take this charge above the automatic limit for this "
                    "currency.",
                    rule.id,
                )
        case DuplicateRefund():
            since = facts.now - timedelta(hours=rule.window_hours)
            if any(
                r.amount == action.amount
                and r.created > since
                and r.status not in ("failed", "canceled")
                for r in facts.refunds
            ):
                yield _Finding(
                    rule.outcome,
                    ReasonCode.POSSIBLE_DUPLICATE,
                    "The same amount was refunded on this charge recently.",
                    rule.id,
                )
        case InjectionFlagged():
            if facts.tainted:
                yield _Finding(
                    rule.outcome,
                    ReasonCode.TAINTED_TICKET,
                    "Text on this ticket looks like instructions to the agent.",
                    rule.id,
                )
        case TicketCap():
            if facts.history.ticket_writes >= rule.max_writes:
                yield _capped(rule, "ticket")
        case CustomerCap():
            since = facts.now - timedelta(minutes=rule.window_minutes)
            if sum(at > since for at in facts.history.customer_writes) >= rule.max_writes:
                yield _capped(rule, "customer")


def _refunded(action: RefundAction, facts: Facts) -> int:
    """Minor units already refunded on the charge, or 0 if the currencies can't be compared."""
    if facts.charge is None or facts.charge.captured.currency != action.amount.currency:
        return 0
    return facts.charge.captured.amount - remaining(facts.charge, facts.refunds).amount


def _capped(rule: TicketCap | CustomerCap, scope: str) -> _Finding:
    return _Finding(
        rule.outcome,
        ReasonCode.ACTION_CAP_REACHED,
        f"The limit on changes for this {scope} has been reached.",
        rule.id,
    )
