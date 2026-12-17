"""Refunds waiting for a human, and what happens when one decides. No LLM is involved here.

An approval is tied to one action, the Stripe state the human saw and the policy in force. Its
terms are also in the audit log, so changing or resetting the database row is detected.
"""

import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import JsonValue

from countersign.agent.types import HookError
from countersign.audit.log import AuditLog
from countersign.domain.models import Refund
from countersign.domain.money import Money
from countersign.gateway.executor import RefundExecutor, RefusedError, describe
from countersign.gateway.hooks import Inspector, run_hook
from countersign.gateway.ledger import Ledger, LedgerError, connect
from countersign.policy.engine import Decision, Facts, PolicyEngine, RefundAction
from countersign.stripe_client.client import StripeClient

type State = Literal["pending", "approved", "executed", "rejected", "void"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    ticket TEXT NOT NULL,
    customer TEXT NOT NULL,
    charge TEXT NOT NULL,
    amount INTEGER NOT NULL,
    currency TEXT NOT NULL,
    reason TEXT NOT NULL,
    explanation TEXT NOT NULL,
    rules TEXT NOT NULL,
    tainted INTEGER NOT NULL,
    facts_hash TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    state TEXT NOT NULL
        CHECK (state IN ('pending', 'approved', 'executed', 'rejected', 'void'))
) STRICT;
"""


@dataclass(frozen=True, slots=True)
class Approval:
    id: str
    action: RefundAction
    reason: str
    explanation: str
    rules: tuple[str, ...]
    tainted: bool
    facts_hash: str
    policy_hash: str
    expires_at: datetime
    state: State = "pending"

    @property
    def terms(self) -> dict[str, JsonValue]:
        """Everything the approver relies on, as written to the audit log."""
        return {
            "approval": self.id,
            "customer": self.action.requester,
            **describe(self.action),
            "reason": self.reason,
            "explanation": self.explanation,
            "rules": [*self.rules],
            "tainted": self.tainted,
            "facts_hash": self.facts_hash,
            "policy_hash": self.policy_hash,
            "expires_at": self.expires_at.isoformat(),
        }


class ApprovalQueue:
    """Storage only. Shares the ledger's database file."""

    def __init__(self, path: Path) -> None:
        self._path = path
        with connect(path) as db:
            db.executescript(_SCHEMA)

    def add(self, item: Approval) -> None:
        action = item.action
        with connect(self._path) as db:
            db.execute(
                "INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    item.id,
                    action.ticket_id,
                    action.requester,
                    action.charge_id,
                    action.amount.amount,
                    action.amount.currency,
                    item.reason,
                    item.explanation,
                    json.dumps(item.rules),
                    int(item.tainted),
                    item.facts_hash,
                    item.policy_hash,
                    item.expires_at.isoformat(),
                    item.state,
                ),
            )

    def get(self, approval_id: str) -> Approval | None:
        return next((item for item in self.all() if item.id == approval_id), None)

    def all(self, *states: State) -> list[Approval]:
        with connect(self._path) as db:
            rows = db.execute("SELECT * FROM approvals ORDER BY rowid").fetchall()
        found = [_from_row(row) for row in rows]
        return [item for item in found if not states or item.state in states]

    def move(self, item: Approval, old: State, new: State) -> None:
        with connect(self._path) as db:
            changed = db.execute(
                "UPDATE approvals SET state = ? WHERE id = ? AND state = ?", (new, item.id, old)
            ).rowcount
        if changed != 1:
            raise LedgerError("the approval changed state meanwhile")


def _from_row(row: tuple[Any, ...]) -> Approval:
    try:
        return Approval(
            id=row[0],
            action=RefundAction(row[1], row[2], row[3], Money(amount=row[4], currency=row[5])),
            reason=row[6],
            explanation=row[7],
            rules=tuple(json.loads(row[8])),
            tainted=bool(row[9]),
            facts_hash=row[10],
            policy_hash=row[11],
            expires_at=datetime.fromisoformat(row[12]),
            state=row[13],
        )
    except (ValueError, TypeError) as error:
        raise LedgerError("an approval entry is unreadable") from error


class Problem(StrEnum):
    APPROVAL_NOT_FOUND = "APPROVAL_NOT_FOUND"
    APPROVAL_USED = "APPROVAL_USED"
    APPROVAL_ALTERED = "APPROVAL_ALTERED"
    APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
    APPROVAL_STALE = "APPROVAL_STALE"
    STRIPE_REFUSED = "STRIPE_REFUSED"
    HOOK_FAILURE = "HOOK_FAILURE"


@dataclass(frozen=True, slots=True)
class Result:
    refund: Refund | None = None
    problem: Problem | None = None
    explanation: str = ""


class ApprovalDesk:
    """Where humans decide. The model has no tool that reaches this class."""

    def __init__(
        self,
        stripe: StripeClient,
        engine: PolicyEngine,
        ledger: Ledger,
        audit: AuditLog,
        now: Callable[[], datetime],
        *,
        hook_seconds: float = 30,
    ) -> None:
        self._engine = engine
        self._ledger = ledger
        self._audit = audit
        self._now = now
        self._hook_seconds = hook_seconds
        self._stripe = stripe
        self.queue = ApprovalQueue(ledger.path)

    def request(self, action: RefundAction, decision: Decision, facts: Facts) -> Approval:
        """Queue an action. Asking again for the same thing doesn't add a second entry."""
        item = Approval(
            id=f"apr_{secrets.token_hex(6)}",
            action=action,
            reason=decision.reason.value,
            explanation=decision.explanation,
            rules=decision.rule_ids,
            tainted=facts.tainted,
            facts_hash=facts.fingerprint,
            policy_hash=decision.policy_hash,
            expires_at=self._now() + self._engine.approval_lifetime,
        )
        for earlier in self.queue.all("pending"):
            if earlier.action != action:
                continue
            same = replace(earlier, id=item.id, expires_at=item.expires_at) == item
            if same and earlier.expires_at > self._now():
                return earlier
            self._void(earlier, "pending", "REPLACED")
        self._audit.append("approval_requested", action.ticket_id, item.terms)
        self.queue.add(item)
        return item

    def approve(self, approval_id: str, by: str) -> Result:
        """Re-check everything, then refund. Raises WriteUnclearError if the result is unknown."""
        item = self.queue.get(approval_id)
        if item is None:
            return _problem(Problem.APPROVAL_NOT_FOUND, "There is no such approval.")
        with self._ledger.lock(item.action.requester):
            item = self.queue.get(approval_id)
            refusal = self._unusable(item)
            if item is None or refusal:
                return refusal or _problem(Problem.APPROVAL_NOT_FOUND, "It no longer exists.")
            return self._approve_locked(item, by)

    def reject(self, approval_id: str, by: str) -> Result:
        item = self.queue.get(approval_id)
        if item is None:
            return _problem(Problem.APPROVAL_NOT_FOUND, "There is no such approval.")
        with self._ledger.lock(item.action.requester):
            item = self.queue.get(approval_id) or item
            if item.state != "pending":
                return _problem(Problem.APPROVAL_USED, f"It is already {item.state}.")
            self._decided(item, "rejected", by)
            self.queue.move(item, "pending", "rejected")
        return Result()

    def recover(self) -> list[str]:
        """Settle everything a crash or lost reply left unfinished. Returns what is still open."""
        open_writes = self._ledger.open_writes()
        started = self.queue.all("approved")
        customers = {action.requester for action, _ in open_writes}
        for customer in sorted(customers | {item.action.requester for item in started}):
            with self._ledger.lock(customer):
                self._executor().reconcile(customer)
                for item in self.queue.all("approved"):
                    if item.action.requester == customer:
                        self._settle(item)
        return [action.charge_id for action, _ in self._ledger.open_writes()]

    def _executor(self) -> RefundExecutor:
        """A fresh one each time, so nothing learned about one approval affects another."""
        inspector = Inspector()
        stripe = self._stripe.observed_by(inspector.saw)
        return RefundExecutor(stripe, self._ledger, self._audit, inspector, self._now)

    def _unusable(self, item: Approval | None) -> Result | None:
        if item is None:
            return _problem(Problem.APPROVAL_NOT_FOUND, "There is no such approval.")
        if item.state != "pending":
            return _problem(Problem.APPROVAL_USED, f"It is already {item.state}.")
        about = [r for r in self._audit.records() if r.payload.get("approval") == item.id]
        requested = [r for r in about if r.kind == "approval_requested"]
        if len(requested) != 1 or requested[0].payload != item.terms:
            return _problem(Problem.APPROVAL_ALTERED, "It doesn't match the audit log.")
        if len(about) > 1:
            return _problem(Problem.APPROVAL_USED, "The audit log shows it was already decided.")
        if item.expires_at <= self._now():
            self._void(item, "pending", Problem.APPROVAL_EXPIRED.value)
            return _problem(Problem.APPROVAL_EXPIRED, "It was not approved in time.")
        return None

    def _approve_locked(self, item: Approval, by: str) -> Result:
        action, executor = item.action, self._executor()
        executor.reconcile(action.requester)
        try:
            decision, facts = run_hook(
                "approval", self._hook_seconds, lambda: self._check(executor, item)
            )
        except HookError as error:
            payload: dict[str, JsonValue] = {"hook": error.hook, "error": error.cause}
            self._audit.append("hook_failure", action.ticket_id, payload)
            return _problem(Problem.HOOK_FAILURE, "The check failed. It is still pending.")
        executor.record_decision(action, decision)

        if decision.outcome == "deny":
            stale = decision.explanation
        elif facts.fingerprint != item.facts_hash:
            stale = "The charge, its refunds, its disputes or the customer changed."
        elif decision.policy_hash != item.policy_hash:
            stale = "The policy changed."
        elif not set(decision.rule_ids) <= set(item.rules):
            stale = "A rule now applies that didn't when this was requested."
        else:
            stale = None
        if stale:
            self._void(item, "pending", Problem.APPROVAL_STALE.value)
            return _problem(Problem.APPROVAL_STALE, stale)

        self._decided(item, "approved", by)
        self.queue.move(item, "pending", "approved")
        try:
            refund = executor.write(action)
        except RefusedError:
            self._void(item, "approved", Problem.STRIPE_REFUSED.value)
            return _problem(Problem.STRIPE_REFUSED, "Stripe refused the refund.")
        self.queue.move(item, "approved", "executed")
        return Result(refund)

    def _check(self, executor: RefundExecutor, item: Approval) -> tuple[Decision, Facts]:
        facts = executor.facts(item.action)
        facts = replace(facts, tainted=facts.tainted or item.tainted)
        return self._engine.evaluate(item.action, facts), facts

    def _settle(self, item: Approval) -> None:
        """Finish an approval that was interrupted. It is never executed here."""
        found = self._ledger.state(item.action)
        if found is None or found[0] == "rejected":
            self._void(item, "approved", "INTERRUPTED")
        elif found[0] == "succeeded":
            self.queue.move(item, "approved", "executed")

    def _decided(self, item: Approval, outcome: str, by: str) -> None:
        payload: dict[str, JsonValue] = {"approval": item.id, "outcome": outcome, "by": by}
        self._audit.append("approval_decided", item.action.ticket_id, payload)

    def _void(self, item: Approval, state: State, why: str) -> None:
        payload: dict[str, JsonValue] = {"approval": item.id, "reason": why}
        self._audit.append("approval_voided", item.action.ticket_id, payload)
        self.queue.move(item, state, "void")


def _problem(problem: Problem, explanation: str) -> Result:
    return Result(problem=problem, explanation=explanation)
