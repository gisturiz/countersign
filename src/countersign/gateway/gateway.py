"""The only code that can reach Stripe on the model's behalf.

Each call goes: strict arguments, pre-hook (policy, for writes), Stripe, post-hook (redact and
flag), model. If any step fails, nothing runs or nothing is shown, and the failure is audited.
"""

import json
import re
from collections.abc import Callable, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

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
from countersign.domain.models import Charge, Dispute
from countersign.gateway.approvals import ApprovalDesk
from countersign.gateway.evidence import find_gaps, write_draft
from countersign.gateway.executor import RefundExecutor, RefusedError, describe_decision
from countersign.gateway.hooks import Inspector, View, run_hook
from countersign.gateway.ledger import BusyError, Ledger, LedgerError
from countersign.gateway.redaction import has_leak
from countersign.gateway.tools import (
    CREATE_REFUND,
    SAVE_DRAFT,
    DraftArgs,
    Reads,
    RefundArgs,
    money,
    read_tools,
    view,
)
from countersign.orders import OrderStore
from countersign.policy.engine import Decision, Facts, PolicyEngine, RefundAction
from countersign.stripe_client.client import StripeClient
from countersign.stripe_client.transport import (
    NotFoundError,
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
        drafts: Path = Path("var/drafts"),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        hook_seconds: float = 30,
    ) -> None:
        self.stripe = stripe
        self.orders = orders
        self.engine = engine
        self.ledger = ledger
        self.audit = audit
        self.now = now
        self.drafts = drafts
        self.hook_seconds = hook_seconds
        self.desk = ApprovalDesk(stripe, engine, ledger, audit, now)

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
        self._reads = Reads(self._stripe, gateway.orders)
        self._read_tools = read_tools(self._stripe, self._reads)
        self._executor = RefundExecutor(
            self._stripe, gateway.ledger, gateway.audit, self._inspector, gateway.now
        )
        self._refund_ids: set[str] = set()
        self._waiting = False
        """A person has something to decide: a queued refund or an evidence draft."""
        self._body = self._hook("ticket_intake", self._intake)
        self._seen_ids = {ticket.requester, *_OBJECT_ID.findall(self._body)}

    @property
    def body(self) -> str:
        return self._body

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return [*(tool.spec for tool in self._read_tools.values()), CREATE_REFUND, SAVE_DRAFT]

    def execute(self, call: ToolCall) -> ToolResult:
        if call.name == CREATE_REFUND.name:
            try:
                args = RefundArgs.model_validate(call.arguments)
            except ValidationError as error:
                return _invalid(error)
            return self._refund(args)
        if call.name == SAVE_DRAFT.name:
            try:
                draft = DraftArgs.model_validate(call.arguments)
            except ValidationError as error:
                return _invalid(error)
            return self._draft(draft)

        tool = self._read_tools.get(call.name)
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
        if self._waiting and finish.outcome not in ("awaiting_approval", "escalated"):
            return "A person has to decide something, so the outcome must be awaiting_approval."
        if not self._waiting and finish.outcome == "awaiting_approval":
            return "Nothing is waiting for approval."
        if set(finish.refund_ids) != self._refund_ids:
            return "refund_ids must list exactly the refunds create_refund made on this ticket."
        return self._unsupported(finish.reply)

    def _unsupported(self, text: str) -> str | None:
        """What the model's own writing contains that it can't have got from a tool."""
        if not set(_OBJECT_ID.findall(text)) <= self._seen_ids:
            return "The text mentions an object ID that no tool returned."
        if has_leak(text):
            return "The text contains an email address, card number or key."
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

    # Refunds

    def _refund(self, args: RefundArgs) -> ToolResult:
        action = RefundAction(self._ticket.id, self._ticket.requester, args.charge_id, args.money)
        try:
            with self._gateway.ledger.lock(action.requester):
                return self._refund_locked(action)
        except BusyError:
            self._record("hook_failure", {"hook": "lock", "error": "BusyError"})
            return _error("failed", "customer_is_busy", advice="Nothing has been refunded.")

    def _refund_locked(self, action: RefundAction) -> ToolResult:
        self._executor.reconcile(action.requester)

        def decide() -> tuple[Decision, Facts | None]:
            facts = self._executor.facts(action)
            return self._gateway.engine.evaluate(action, facts), facts

        status: ToolStatus = "ok"
        try:
            decision, facts = self._hook("pre_tool", decide)
        except HookError:
            decision, facts, status = self._gateway.engine.hook_failure(), None, "failed"
        self._executor.record_decision(action, decision)
        if decision.outcome == "allow":
            return self._write(action)
        if decision.outcome == "require_approval" and facts is not None:
            self._gateway.desk.request(action, decision, facts)
            self._waiting = True
            return _blocked(
                status,
                decision,
                "Nothing has been refunded. It is queued for a person. Finish as "
                "awaiting_approval, and don't tell the customer it was refunded.",
            )
        return _blocked(
            status, decision, "Nothing has been refunded. Don't try this again on this ticket."
        )

    def _write(self, action: RefundAction) -> ToolResult:
        try:
            created = self._executor.write(action)
        except LedgerError:
            return _error("failed", "hook_failure")
        except RefusedError:
            return _error("ok", "stripe_refused", advice="Nothing was refunded. Escalate.")
        self._refund_ids.add(created.id)
        # Report what Stripe now holds, not what we asked for. Any doubt goes to a human.
        try:
            refund, left = self._executor.read_back(created)
            return self._show(
                {"status": "refund_created", "refund": view(refund), "left_to_refund": money(left)}
            )
        except Exception as error:
            self._record(
                "write_result",
                {"refund": created.id, "state": "unconfirmed", "error": type(error).__name__},
            )
            raise WriteUnclearError("the refund could not be confirmed") from error

    # Evidence drafts

    def _draft(self, args: DraftArgs) -> ToolResult:
        who = self._ticket.requester

        def decide() -> tuple[Decision, Dispute | None, Charge | None]:
            dispute: Dispute | None = None
            charge: Charge | None = None
            with suppress(NotFoundError):
                dispute, charge = self._reads.own_dispute(who, args.dispute_id)
            self._inspector.inspect_raw()
            now = self._gateway.now()
            return self._gateway.engine.evaluate_draft(dispute, now), dispute, charge

        status: ToolStatus = "ok"
        try:
            decision, dispute, charge = self._hook("pre_tool", decide)
        except HookError:
            decision = self._gateway.engine.hook_failure()
            dispute, charge, status = None, None, "failed"
        about: dict[str, JsonValue] = {"tool": SAVE_DRAFT.name, "dispute": args.dispute_id}
        self._record("policy_decision", {**about, **describe_decision(decision)})
        if decision.outcome != "allow" or dispute is None or charge is None:
            return _blocked(status, decision, "No draft was saved. Explain why and escalate.")
        problem = self._unsupported(args.argument)
        if problem:
            return _error("malformed", "invalid_argument", problem=problem)

        order = self._gateway.orders.get(charge.id)
        path = self._gateway.drafts / f"{dispute.id}-{self._ticket.id}.md"
        if path.exists():
            return _error("ok", "draft_exists", advice="A person may have edited it.")
        gaps = find_gaps(dispute, order)
        self._record("draft_saved", {"dispute": dispute.id, "gaps": len(gaps)})
        try:
            write_draft(
                path,
                self._ticket.id,
                dispute,
                charge,
                order,
                self._inspector.restore(args.argument),
                tainted=self._inspector.tainted,
            )
        except OSError as error:
            self._record("hook_failure", {"hook": "draft", "error": type(error).__name__})
            return _error("failed", "draft_not_saved")
        self._waiting = True
        return self._show(
            {
                "status": "draft_saved",
                "gaps": gaps,
                "advice": "Nothing was sent to Stripe. A person must complete and submit it.",
            }
        )

    def _record(self, kind: AuditKind, payload: dict[str, JsonValue]) -> None:
        self._gateway.audit.append(kind, self._ticket.id, payload)


def _blocked(status: ToolStatus, decision: Decision, advice: str) -> ToolResult:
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


def _json(body: dict[str, JsonValue]) -> str:
    return json.dumps(body, separators=(",", ":"))


def _invalid(error: ValidationError) -> ToolResult:
    fields = sorted({str(e["loc"][0]) if e["loc"] else "arguments" for e in error.errors()})
    return _error("malformed", "invalid_arguments", fields=[*fields])


def _error(status: ToolStatus, code: str, **details: JsonValue) -> ToolResult:
    return ToolResult(status, _json({"error": code, **details}))
