"""The tools the model can call: strict arguments, ownership checks and selected fields."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from countersign.agent.types import ToolSpec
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
from countersign.gateway.hooks import Untrusted, View
from countersign.orders import OrderStore
from countersign.stripe_client.client import StripeClient
from countersign.stripe_client.transport import NotFoundError

_MAX_MESSAGES = 10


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


class RefundArgs(_Args):
    charge_id: ChargeId
    amount_minor_units: int = Field(gt=0, le=10**12)
    currency: str = Field(pattern="^[a-z]{3}$")

    @model_validator(mode="after")
    def _is_money(self) -> Self:
        _ = self.money
        return self

    @property
    def money(self) -> Money:
        return Money(amount=self.amount_minor_units, currency=self.currency)


CREATE_REFUND = ToolSpec(
    "create_refund",
    "Refund part or all of a charge. Policy decides whether it runs, waits for a person or is "
    "denied; the result says which. Copy the amount in minor units and the currency from "
    "get_charge, and check what is left to refund first.",
    RefundArgs.model_json_schema(),
)


class DraftArgs(_Args):
    dispute_id: DisputeId
    argument: str = Field(min_length=1, max_length=5_000)


SAVE_DRAFT = ToolSpec(
    "save_evidence_draft",
    "Save a draft response to a dispute for a person to review. Nothing is sent to Stripe. Write "
    "the argument from facts the tools returned. Facts and missing evidence are added for you. "
    "One draft per dispute and ticket, so read everything first.",
    DraftArgs.model_json_schema(),
)


@dataclass(frozen=True, slots=True)
class ReadTool:
    spec: ToolSpec
    parse: Callable[[dict[str, JsonValue]], Any]
    run: Callable[[str, Any], View]
    """Called with the ticket's verified requester and the parsed arguments."""


def read_tools(stripe: StripeClient, reads: "Reads") -> dict[str, ReadTool]:
    tools = (
        _tool(
            "get_customer",
            "The customer this ticket is about, and whether they are under review.",
            NoArgs,
            lambda who, _: view(stripe.customer(_customer(who))),
        ),
        _tool(
            "list_charges",
            "The customer's 10 most recent charges, newest first, including declined ones. "
            "Use it when the ticket gives no ID.",
            NoArgs,
            reads.list_charges,
        ),
        _tool(
            "get_charge",
            "One charge: amount, refunded so far, dispute flag and decline code.",
            ChargeArgs,
            lambda who, args: view(reads.own_charge(who, args.charge_id)),
        ),
        _tool(
            "get_payment_intent",
            "One PaymentIntent: status, latest charge and last decline code.",
            PaymentIntentArgs,
            reads.get_payment_intent,
        ),
        _tool(
            "list_refunds", "Every refund on a charge, with status.", ChargeArgs, reads.list_refunds
        ),
        _tool("list_disputes", "Every dispute on a charge.", ChargeArgs, reads.list_disputes),
        _tool(
            "get_dispute",
            "One dispute: reason, status and evidence deadline.",
            DisputeArgs,
            reads.get_dispute,
        ),
        _tool(
            "list_payouts",
            "The connected account's 10 most recent payouts, newest first.",
            NoArgs,
            reads.list_payouts,
        ),
        _tool(
            "get_payout",
            "One payout: status, arrival date and failure code.",
            PayoutArgs,
            lambda who, args: view(stripe.payout(_account(who), args.payout_id)),
        ),
        _tool(
            "get_order_context",
            "Shipping facts and recent messages for a charge, from the merchant's order system.",
            ChargeArgs,
            reads.get_order_context,
        ),
    )
    return {tool.spec.name: tool for tool in tools}


class Reads:
    def __init__(self, stripe: StripeClient, orders: OrderStore) -> None:
        self._stripe = stripe
        self._orders = orders

    def own_charge(self, who: str, charge_id: str) -> Charge:
        customer = _customer(who)
        charge = self._stripe.charge(charge_id)
        if charge.customer != customer:
            raise NotFoundError("not owned")
        return charge

    def own_dispute(self, who: str, dispute_id: str) -> tuple[Dispute, Charge]:
        _customer(who)
        dispute = self._stripe.dispute(dispute_id)
        return dispute, self.own_charge(who, dispute.charge)

    def list_charges(self, who: str, _: NoArgs) -> View:
        page = self._stripe.recent_charges(_customer(who))
        return {"charges": [view(c) for c in page.items], "has_more": page.has_more}

    def get_payment_intent(self, who: str, args: PaymentIntentArgs) -> View:
        customer = _customer(who)
        intent = self._stripe.payment_intent(args.payment_intent_id)
        if intent.customer != customer:
            raise NotFoundError("not owned")
        return view(intent)

    def list_refunds(self, who: str, args: ChargeArgs) -> View:
        charge = self.own_charge(who, args.charge_id)
        return {"refunds": [view(r) for r in self._stripe.all_refunds(charge.id)]}

    def list_disputes(self, who: str, args: ChargeArgs) -> View:
        charge = self.own_charge(who, args.charge_id)
        return {"disputes": [view(d) for d in self._stripe.all_disputes(charge.id)]}

    def get_dispute(self, who: str, args: DisputeArgs) -> View:
        return view(self.own_dispute(who, args.dispute_id)[0])

    def list_payouts(self, who: str, _: NoArgs) -> View:
        page = self._stripe.recent_payouts(_account(who))
        return {"payouts": [view(p) for p in page.items], "has_more": page.has_more}

    def get_order_context(self, who: str, args: ChargeArgs) -> View:
        charge = self.own_charge(who, args.charge_id)
        order = self._orders.get(charge.id)
        if order is None:
            raise NotFoundError("no order")
        return {
            "order_id": order.order_id,
            "carrier": order.carrier,
            "has_tracking_number": order.tracking_number is not None,
            "shipped_at": order.shipped_at and order.shipped_at.isoformat(),
            "delivered_at": order.delivered_at and order.delivered_at.isoformat(),
            "message_count": len(order.messages),
            "recent_messages": [
                {
                    "at": message.at.isoformat(),
                    "sender": message.sender,
                    "text": Untrusted(f"{message.sender}_message", message.text),
                }
                for message in order.messages[-_MAX_MESSAGES:]
            ],
        }


def _tool[A: _Args](
    name: str, description: str, args: type[A], run: Callable[[str, A], View]
) -> ReadTool:
    return ReadTool(ToolSpec(name, description, args.model_json_schema()), args.model_validate, run)


def _customer(requester: str) -> str:
    if not requester.startswith("cus_"):
        raise NotFoundError("ticket is not about a customer")
    return requester


def _account(requester: str) -> str:
    if not requester.startswith("acct_"):
        raise NotFoundError("ticket is not about a connected account")
    return requester


def view(item: Customer | Charge | PaymentIntent | Refund | Dispute | Payout) -> View:
    """Domain types hold no personal data or free text, so their fields are the allowlist."""
    fields: View = item.model_dump(mode="json", exclude={"livemode", "action"})
    for name in type(item).model_fields:
        value = getattr(item, name)
        if isinstance(value, Money):
            fields[name] = money(value)
    return fields


def money(value: Money) -> View:
    return {"minor_units": value.amount, "currency": value.currency, "display": str(value)}
