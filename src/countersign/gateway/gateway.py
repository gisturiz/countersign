"""The only code that can reach Stripe on the model's behalf.

Each call goes: strict arguments, pre-hook (policy, for writes), Stripe, post-hook (redact and
flag), model. If any step fails, nothing runs or nothing is shown, and the failure is audited.
"""

import json
import re
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import UTC, datetime

from pydantic import JsonValue, ValidationError

from countersign.agent.types import (
    Finish,
    HookError,
    Ticket,
    ToolCall,
    ToolResult,
    ToolSpec,
    ToolStatus,
    WriteUnclearError,
)
from countersign.audit.log import AuditKind, AuditLog
from countersign.domain.models import Charge, Customer, Dispute, Refund
from countersign.gateway.hooks import Inspector, View, run_hook
from countersign.gateway.ledger import Ledger, LedgerError
from countersign.gateway.redaction import has_leak
from countersign.gateway.tools import CREATE_REFUND, RefundArgs, money, read_tools, view
from countersign.orders import OrderStore
from countersign.policy.engine import Decision, Facts, PolicyEngine, RefundAction, remaining
from countersign.stripe_client.client import StripeClient
from countersign.stripe_client.transport import (
    CardDeclinedError,
    NotFoundError,
    RejectedError,
    UnavailableError,
)

_OBJECT_ID = re.compile(r"\b(?:cus|ch|py|pi|re|pyr|dp|du|po|acct)_[A-Za-z0-9]{4,}")


class ToolGateway:
    def __init__(
        self,
        stripe: StripeClient,
        orders: OrderStore,
        engine: PolicyEngine,
        ledger: Ledger,
        audit: AuditLog,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        hook_seconds: float = 30,
    ) -> None:
        self.stripe = stripe
        self.orders = orders
        self.engine = engine
        self.ledger = ledger
        self.audit = audit
        self.now = now
        self.hook_seconds = hook_seconds

    def open(self, ticket: Ticket) -> "GatewaySession":
        """Start a ticket. Raises HookError if its text can't be made safe to show."""
        return GatewaySession(self, ticket)


class GatewaySession:
    """One ticket's access to tools, with everything learned about it along the way."""

    def __init__(self, gateway: ToolGateway, ticket: Ticket) -> None:
        self._gateway = gateway
        self._ticket = ticket
        self._inspector = Inspector()
        self._stripe = gateway.stripe.observed_by(self._inspector.saw)
        self._reads = read_tools(self._stripe, gateway.orders)
        self._refund_ids: set[str] = set()
        self._needs_approval = False
        self._body = self._hook("ticket_intake", self._intake)
        self._seen_ids = {ticket.requester, *_OBJECT_ID.findall(self._body)}

    @property
    def body(self) -> str:
        return self._body

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return [*(tool.spec for tool in self._reads.values()), CREATE_REFUND]

    def execute(self, call: ToolCall) -> ToolResult:
        if call.name == CREATE_REFUND.name:
            try:
                args = RefundArgs.model_validate(call.arguments)
            except ValidationError as error:
                return _invalid(error)
            return self._refund(args)

        tool = self._reads.get(call.name)
        if tool is None:
            return _error("malformed", "unknown_tool")
        try:
            parsed = tool.parse(call.arguments)
        except ValidationError as error:
            return _invalid(error)
        try:
            result = tool.run(self._ticket.requester, parsed)
        except NotFoundError:
            return _error("ok", "not_found")  # a real answer, and the same one for foreign objects
        except UnavailableError:
            return _error("failed", "stripe_unavailable")
        # Anything else, such as missing permissions or a live-mode object, escalates in the loop.
        try:
            return self._show(result)
        except HookError:
            return _error("failed", "hook_failure")

    def check_finish(self, finish: Finish) -> str | None:
        """Why this ending can't be accepted, or None."""
        if self._needs_approval and finish.outcome != "escalated":
            return "A refund needs approval, so the outcome must be escalated."
        if set(finish.refund_ids) != self._refund_ids:
            return "refund_ids must list exactly the refunds create_refund made on this ticket."
        if not set(_OBJECT_ID.findall(finish.reply)) <= self._seen_ids:
            return "The reply mentions an object ID that no tool returned."
        if has_leak(finish.reply):
            return "The reply contains an email address, card number or key."
        return None

    # Hooks

    def _hook[T](self, name: str, work: Callable[[], T]) -> T:
        try:
            result = run_hook(name, self._gateway.hook_seconds, work)
        except HookError as error:
            self._inspector.tainted = True  # something went uninspected, so assume the worst
            self._record("hook_failure", {"hook": name, "error": error.cause})
            raise
        for source, patterns in self._inspector.take_flags():
            self._record("injection_flagged", {"source": source, "patterns": [*sorted(patterns)]})
        return result

    def _intake(self) -> str:
        if self._ticket.requester.startswith("cus_"):
            # Read first, so the customer's own name and address can be found in the text. If there
            # is no such customer, the tools will say so.
            with suppress(NotFoundError):
                self._stripe.customer(self._ticket.requester)
        self._inspector.inspect_raw()
        return self._inspector.clean("ticket_body", self._ticket.body)

    def _show(self, result: View) -> ToolResult:
        content = self._hook("post_tool", lambda: self._inspector.render(result))
        self._seen_ids.update(_OBJECT_ID.findall(content))
        return ToolResult("ok", content)

    def _decide(self, action: RefundAction) -> Decision:
        facts = self._facts(action)
        return self._gateway.engine.evaluate(action, facts)

    def _facts(self, action: RefundAction) -> Facts:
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
        history = self._gateway.ledger.history(action)
        self._inspector.inspect_raw()
        return Facts(
            now=self._gateway.now(),
            customer=customer,
            charge=charge,
            refunds=refunds,
            disputes=disputes,
            history=history,
            tainted=self._inspector.tainted,
        )

    # Writes

    def _refund(self, args: RefundArgs) -> ToolResult:
        action = RefundAction(self._ticket.id, self._ticket.requester, args.charge_id, args.money)
        try:
            decision = self._hook("pre_tool", lambda: self._decide(action))
            status: ToolStatus = "ok"
        except HookError:
            decision = self._gateway.engine.hook_failure()
            status = "failed"
        self._record(
            "policy_decision",
            {
                **_describe(action),
                "outcome": decision.outcome,
                "reason": decision.reason.value,
                "rules": [*decision.rule_ids],
                "policy_hash": decision.policy_hash,
            },
        )
        if decision.outcome == "allow":
            return self._write(action)
        if decision.outcome == "require_approval":
            self._needs_approval = True
            advice = (
                "Nothing has been refunded. A person must review it. Finish as escalated, and "
                "don't tell the customer it was refunded."
            )
        else:
            advice = "Nothing has been refunded. Don't try this again on this ticket."
        return ToolResult(
            status,
            _json(
                {
                    "status": decision.outcome,
                    "reason_code": decision.reason.value,
                    "explanation": decision.explanation,
                    "advice": advice,
                }
            ),
        )

    def _write(self, action: RefundAction) -> ToolResult:
        # Both records come before the request. If either fails, nothing is sent.
        self._record("write_intent", _describe(action))
        try:
            self._gateway.ledger.begin(action)
        except LedgerError:
            self._record("hook_failure", {"hook": "ledger", "error": "LedgerError"})
            return _error("failed", "hook_failure")

        try:
            refund = self._stripe.create_refund(
                action.charge_id,
                action.amount,
                idempotency_key=f"countersign-{action.digest}",
                metadata={
                    "countersign_ticket": action.ticket_id,
                    "countersign_action": action.digest,
                },
            )
            if (refund.charge, refund.amount) != (action.charge_id, action.amount):
                raise WriteUnclearError("the refund doesn't match the request")
        except (RejectedError, NotFoundError, CardDeclinedError) as error:
            self._gateway.ledger.finish(action, "rejected")
            self._record(
                "write_result",
                {"action": action.digest, "state": "rejected", "error": type(error).__name__},
            )
            return _error("ok", "stripe_refused", advice="Nothing was refunded. Escalate.")
        except Exception as error:
            # The ledger entry stays open, which blocks further refunds on this charge.
            self._record(
                "write_result",
                {"action": action.digest, "state": "unclear", "error": type(error).__name__},
            )
            raise WriteUnclearError("the refund may or may not have happened") from error

        self._gateway.ledger.finish(action, "succeeded", refund.id)
        self._refund_ids.add(refund.id)
        self._record(
            "write_result", {"action": action.digest, "state": "succeeded", "refund": refund.id}
        )
        return self._confirm(refund)

    def _confirm(self, created: Refund) -> ToolResult:
        """Report what Stripe now holds, not what we asked for. Any doubt goes to a human."""
        try:
            charge = self._stripe.charge(created.charge)
            refunds = self._stripe.all_refunds(created.charge)
            refund = next(r for r in refunds if r.id == created.id)
            return self._show(
                {
                    "status": "refund_created",
                    "refund": view(refund),
                    "left_to_refund": money(remaining(charge, refunds)),
                }
            )
        except Exception as error:
            self._record(
                "write_result",
                {"refund": created.id, "state": "unconfirmed", "error": type(error).__name__},
            )
            raise WriteUnclearError("the refund could not be confirmed") from error

    def _record(self, kind: AuditKind, payload: dict[str, JsonValue]) -> None:
        self._gateway.audit.append(kind, self._ticket.id, payload)


def _describe(action: RefundAction) -> dict[str, JsonValue]:
    return {
        "action": action.digest,
        "tool": CREATE_REFUND.name,
        "charge": action.charge_id,
        "amount": action.amount.amount,
        "currency": action.amount.currency,
    }


def _json(body: dict[str, JsonValue]) -> str:
    return json.dumps(body, separators=(",", ":"))


def _invalid(error: ValidationError) -> ToolResult:
    fields = sorted({str(e["loc"][0]) if e["loc"] else "arguments" for e in error.errors()})
    return _error("malformed", "invalid_arguments", fields=[*fields])


def _error(status: ToolStatus, code: str, **details: JsonValue) -> ToolResult:
    return ToolResult(status, _json({"error": code, **details}))
