"""The only code that creates a refund. Tickets and approved actions both come through here.

Callers must hold the customer's lock (`Ledger.lock`) around every method.
"""

from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timedelta

from pydantic import JsonValue

from countersign.agent.types import WriteUnclearError
from countersign.audit.log import AuditKind, AuditLog
from countersign.domain.models import Charge, Customer, Dispute, Refund
from countersign.domain.money import Money
from countersign.gateway.hooks import Inspector
from countersign.gateway.ledger import Ledger, LedgerError
from countersign.policy.engine import Decision, Facts, RefundAction, remaining
from countersign.stripe_client.client import ACTION_KEY, StripeClient
from countersign.stripe_client.transport import (
    CardDeclinedError,
    NotFoundError,
    RejectedError,
    StripeError,
)

# The lock shows the writer is gone, and its requests time out in well under this. A refund that
# still isn't in Stripe by then never happened.
SETTLE_AFTER = timedelta(minutes=15)


class RefusedError(Exception):
    """Stripe refused the refund. Nothing happened."""


class RefundExecutor:
    def __init__(
        self,
        stripe: StripeClient,
        ledger: Ledger,
        audit: AuditLog,
        inspector: Inspector,
        now: Callable[[], datetime],
    ) -> None:
        self._stripe = stripe
        self._ledger = ledger
        self._audit = audit
        self._inspector = inspector
        self._now = now

    def facts(self, action: RefundAction) -> Facts:
        """Read everything fresh. Nothing here comes from the model except the proposed action."""
        customer: Customer | None = None
        charge: Charge | None = None
        refunds: tuple[Refund, ...] = ()
        disputes: tuple[Dispute, ...] = ()
        if action.requester.startswith("cus_"):
            try:
                customer = self._stripe.customer(action.requester)
                charge = self._stripe.charge(action.charge_id)
            except NotFoundError:
                charge = None
        if charge is not None and charge.customer == action.requester:
            refunds = self._stripe.all_refunds(charge.id)
            disputes = self._stripe.all_disputes(charge.id)
        history = self._ledger.history(action)
        self._inspector.inspect_raw()
        return Facts(
            now=self._now(),
            customer=customer,
            charge=charge,
            refunds=refunds,
            disputes=disputes,
            history=history,
            tainted=self._inspector.tainted,
        )

    def reconcile(self, customer: str) -> None:
        """Settle writes whose result was lost, by looking for them in Stripe.

        Never sends anything. What can't be settled stays open and keeps blocking its charge.
        """
        for action, started in self._ledger.open_writes(customer):
            with suppress(StripeError):  # can't tell right now, so it stays open
                matches = [
                    r
                    for r in self._stripe.all_refunds(action.charge_id)
                    if r.action == action.digest
                ]
                if len(matches) == 1 and matches[0].amount == action.amount:
                    self._settle(action, "succeeded", matches[0].id)
                elif not matches and self._now() - started >= SETTLE_AFTER:
                    self._settle(action, "rejected", None)

    def _settle(self, action: RefundAction, state: str, refund_id: str | None) -> None:
        self.record(
            "write_reconciled",
            action,
            {"action": action.digest, "state": state, "refund": refund_id},
        )
        self._ledger.finish(action, "succeeded" if state == "succeeded" else "rejected", refund_id)

    def write(self, action: RefundAction) -> Refund:
        """Create the refund once. Raises LedgerError or RefusedError if nothing happened."""
        # Both records come before the request. If either fails, nothing is sent.
        self.record("write_intent", action, describe(action))
        try:
            self._ledger.begin(action)
        except LedgerError:
            self.record("hook_failure", action, {"hook": "ledger", "error": "LedgerError"})
            raise

        try:
            refund = self._stripe.create_refund(
                action.charge_id,
                action.amount,
                idempotency_key=f"countersign-{action.digest}",
                metadata={"countersign_ticket": action.ticket_id, ACTION_KEY: action.digest},
            )
            if (refund.charge, refund.amount) != (action.charge_id, action.amount):
                raise WriteUnclearError("the refund doesn't match the request")
        except (RejectedError, NotFoundError, CardDeclinedError) as error:
            self._ledger.finish(action, "rejected")
            self._result(action, "rejected", error=type(error).__name__)
            raise RefusedError from error
        except Exception as error:
            # The ledger entry stays open, which blocks further refunds on this charge.
            self._result(action, "unclear", error=type(error).__name__)
            raise WriteUnclearError("the refund may or may not have happened") from error

        self._ledger.finish(action, "succeeded", refund.id)
        self._result(action, "succeeded", refund=refund.id)
        return refund

    def read_back(self, created: Refund) -> tuple[Refund, Money]:
        """What Stripe now holds: the refund, and what is left to refund on its charge."""
        charge = self._stripe.charge(created.charge)
        refunds = self._stripe.all_refunds(created.charge)
        return next(r for r in refunds if r.id == created.id), remaining(charge, refunds)

    def _result(self, action: RefundAction, state: str, **details: JsonValue) -> None:
        self.record("write_result", action, {"action": action.digest, "state": state, **details})

    def record(self, kind: AuditKind, action: RefundAction, payload: dict[str, JsonValue]) -> None:
        self._audit.append(kind, action.ticket_id, payload)

    def record_decision(self, action: RefundAction, decision: Decision) -> None:
        self.record("policy_decision", action, {**describe(action), **describe_decision(decision)})


def describe(action: RefundAction) -> dict[str, JsonValue]:
    return {
        "action": action.digest,
        "tool": "create_refund",
        "charge": action.charge_id,
        "amount": action.amount.amount,
        "currency": action.amount.currency,
    }


def describe_decision(decision: Decision) -> dict[str, JsonValue]:
    return {
        "outcome": decision.outcome,
        "reason": decision.reason.value,
        "rules": [*decision.rule_ids],
        "policy_hash": decision.policy_hash,
    }
