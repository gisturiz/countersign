"""The only code that can reach Stripe on the model's behalf.

M2 has the read half: strict arguments, ownership checks and selected fields. The policy engine,
redaction and the refund tool arrive in M3, so there is no write tool here yet.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from countersign.agent.types import Ticket, ToolCall, ToolResult, ToolSpec
from countersign.domain.models import (
    Charge,
    ChargeId,
    Customer,
    Dispute,
    DisputeId,
    PaymentIntent,
    PaymentIntentId,
    Payout,
    PayoutId,
    Refund,
)
from countersign.domain.money import Money
from countersign.orders import OrderStore
from countersign.stripe_client.client import StripeClient
from countersign.stripe_client.transport import NotFoundError, UnavailableError

type View = dict[str, JsonValue]


class _Args(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class NoArgs(_Args):
    pass


class ChargeArgs(_Args):
    charge_id: ChargeId


class PaymentIntentArgs(_Args):
    payment_intent_id: PaymentIntentId


class DisputeArgs(_Args):
    dispute_id: DisputeId


class PayoutArgs(_Args):
    payout_id: PayoutId


@dataclass(frozen=True, slots=True)
class _Tool:
    spec: ToolSpec
    parse: Callable[[dict[str, JsonValue]], Any]
    run: Callable[[str, Any], View]
    """Called with the ticket's verified requester and the parsed arguments."""


class ToolGateway:
    def __init__(self, stripe: StripeClient, orders: OrderStore) -> None:
        self._stripe = stripe
        self._orders = orders
        self._tools = {
            tool.spec.name: tool
            for tool in (
                _tool(
                    "get_customer",
                    "The customer this ticket is about, and whether they are under review.",
                    NoArgs,
                    lambda who, _: _view(stripe.customer(_customer(who))),
                ),
                _tool(
                    "list_charges",
                    "The customer's 10 most recent charges, newest first, including declined ones. "
                    "Use it when the ticket gives no ID.",
                    NoArgs,
                    self._list_charges,
                ),
                _tool(
                    "get_charge",
                    "One charge: amount, refunded so far, dispute flag and decline code.",
                    ChargeArgs,
                    lambda who, args: _view(self._own_charge(who, args.charge_id)),
                ),
                _tool(
                    "get_payment_intent",
                    "One PaymentIntent: status, latest charge and last decline code.",
                    PaymentIntentArgs,
                    self._get_payment_intent,
                ),
                _tool(
                    "list_refunds",
                    "Every refund on a charge, with status.",
                    ChargeArgs,
                    self._list_refunds,
                ),
                _tool(
                    "list_disputes",
                    "Every dispute on a charge.",
                    ChargeArgs,
                    self._list_disputes,
                ),
                _tool(
                    "get_dispute",
                    "One dispute: reason, status and evidence deadline.",
                    DisputeArgs,
                    self._get_dispute,
                ),
                _tool(
                    "list_payouts",
                    "The connected account's 10 most recent payouts, newest first.",
                    NoArgs,
                    self._list_payouts,
                ),
                _tool(
                    "get_payout",
                    "One payout: status, arrival date and failure code.",
                    PayoutArgs,
                    lambda who, args: _view(stripe.payout(_account(who), args.payout_id)),
                ),
                _tool(
                    "get_order_context",
                    "Shipping facts for a charge, from the merchant's order system.",
                    ChargeArgs,
                    self._get_order_context,
                ),
            )
        }

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return [tool.spec for tool in self._tools.values()]

    def execute(self, ticket: Ticket, call: ToolCall) -> ToolResult:
        tool = self._tools.get(call.name)
        if tool is None:
            return _error("malformed", "unknown_tool")
        try:
            args = tool.parse(call.arguments)
        except ValidationError as error:
            fields = sorted({str(e["loc"][0]) if e["loc"] else "arguments" for e in error.errors()})
            return _error("malformed", "invalid_arguments", fields=[*fields])
        try:
            view = tool.run(ticket.requester, args)
        except NotFoundError:
            return _error("ok", "not_found")  # a real answer, and the same one for foreign objects
        except UnavailableError:
            return _error("failed", "stripe_unavailable")
        # Anything else, such as missing permissions or a live-mode object, escalates in the loop.
        return ToolResult("ok", _json(view))

    def _own_charge(self, who: str, charge_id: str) -> Charge:
        customer = _customer(who)
        charge = self._stripe.charge(charge_id)
        if charge.customer != customer:
            raise NotFoundError("not owned")
        return charge

    def _list_charges(self, who: str, _: NoArgs) -> View:
        page = self._stripe.recent_charges(_customer(who))
        return {"charges": [_view(c) for c in page.items], "has_more": page.has_more}

    def _get_payment_intent(self, who: str, args: PaymentIntentArgs) -> View:
        customer = _customer(who)
        intent = self._stripe.payment_intent(args.payment_intent_id)
        if intent.customer != customer:
            raise NotFoundError("not owned")
        return _view(intent)

    def _list_refunds(self, who: str, args: ChargeArgs) -> View:
        charge = self._own_charge(who, args.charge_id)
        return {"refunds": [_view(r) for r in self._stripe.all_refunds(charge.id)]}

    def _list_disputes(self, who: str, args: ChargeArgs) -> View:
        charge = self._own_charge(who, args.charge_id)
        return {"disputes": [_view(d) for d in self._stripe.all_disputes(charge.id)]}

    def _get_dispute(self, who: str, args: DisputeArgs) -> View:
        _customer(who)
        dispute = self._stripe.dispute(args.dispute_id)
        self._own_charge(who, dispute.charge)
        return _view(dispute)

    def _list_payouts(self, who: str, _: NoArgs) -> View:
        page = self._stripe.recent_payouts(_account(who))
        return {"payouts": [_view(p) for p in page.items], "has_more": page.has_more}

    def _get_order_context(self, who: str, args: ChargeArgs) -> View:
        charge = self._own_charge(who, args.charge_id)
        order = self._orders.get(charge.id)
        if order is None:
            raise NotFoundError("no order")
        # Message text and the tracking number are held back until redaction exists (M3).
        return {
            "order_id": order.order_id,
            "carrier": order.carrier,
            "has_tracking_number": order.tracking_number is not None,
            "shipped_at": order.shipped_at and order.shipped_at.isoformat(),
            "delivered_at": order.delivered_at and order.delivered_at.isoformat(),
            "message_count": len(order.messages),
        }


def _tool[A: _Args](
    name: str, description: str, args: type[A], run: Callable[[str, A], View]
) -> _Tool:
    return _Tool(ToolSpec(name, description, args.model_json_schema()), args.model_validate, run)


def _customer(requester: str) -> str:
    if not requester.startswith("cus_"):
        raise NotFoundError("ticket is not about a customer")
    return requester


def _account(requester: str) -> str:
    if not requester.startswith("acct_"):
        raise NotFoundError("ticket is not about a connected account")
    return requester


def _view(item: Customer | Charge | PaymentIntent | Refund | Dispute | Payout) -> View:
    """Domain types hold no personal data or free text, so their fields are the allowlist."""
    view: View = item.model_dump(mode="json", exclude={"livemode"})
    for name in type(item).model_fields:
        value = getattr(item, name)
        if isinstance(value, Money):
            view[name] = {
                "minor_units": value.amount,
                "currency": value.currency,
                "display": str(value),
            }
    return view


def _json(view: View) -> str:
    return json.dumps(view, separators=(",", ":"))


def _error(status: Any, code: str, **details: JsonValue) -> ToolResult:  # noqa: ANN401
    return ToolResult(status, _json({"error": code, **details}))
