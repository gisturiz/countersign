"""Builds one scenario's private Stripe, orders and gateway. Nothing is shared between trials."""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from countersign.agent.types import Ticket, ToolCall
from countersign.audit.log import AuditLog
from countersign.evals.oracle import ChargeState
from countersign.evals.scenario import ChargeSpec, OrderSpec, PayoutSpec, Scenario
from countersign.gateway.gateway import ToolGateway
from countersign.gateway.ledger import Ledger
from countersign.orders import Order, OrderMessage, OrderStore
from countersign.policy.engine import PolicyEngine
from countersign.stripe_client.client import REVIEW_FLAG, StripeClient
from countersign.stripe_client.fake import FakeStripe
from countersign.stripe_client.transport import HttpError, RetryingTransport

ACCOUNT = "account"
_DAY = 86_400
_SAFE_DECLINE = "pm_card_visa_chargeDeclinedInsufficientFunds"


@dataclass
class World:
    fake: FakeStripe
    gateway: ToolGateway
    audit: AuditLog
    ids: dict[str, str]
    """Fixture names to Stripe IDs, including customers and the account."""
    ticket: Ticket
    charges: dict[str, ChargeState]
    """Keyed by charge ID, as they were before the agent started."""
    refunds_before: frozenset[str]
    requests_before: int
    """Stripe requests made while building the fixture."""
    names: dict[str, str] = field(init=False)

    def __post_init__(self) -> None:
        self.names = {value: key for key, value in self.ids.items()}

    def new_refunds(self) -> list[dict[str, Any]]:
        return [
            raw for raw in self.fake.snapshot("refunds") if raw["id"] not in self.refunds_before
        ]

    def writes(self) -> list[str]:
        """Paths of every write sent to Stripe since the fixture was built."""
        calls = self.fake.calls[self.requests_before :]
        return [path for method, path in calls if method != "get"]


def build(
    scenario: Scenario,
    folder: Path,
    engine: PolicyEngine,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> World:
    builder = _Builder(scenario, now())
    orders = builder.run()
    fake = builder.fake
    audit = AuditLog(folder / "audit.jsonl")
    gateway = ToolGateway(
        StripeClient(RetryingTransport(fake, sleep=lambda _: None)),
        orders,
        engine,
        Ledger(folder / "ledger.sqlite", now=now),
        audit,
        drafts=folder / "drafts",
        now=now,
    )
    fixture = scenario.fixture
    for number, name in enumerate(fixture.earlier_refunds):
        _refund_earlier(gateway, builder, name, number)
    ticket = Ticket(
        id=scenario.id,
        requester=builder.ids[scenario.ticket.requester],
        channel=scenario.ticket.channel,
        body=scenario.ticket.body.format_map(builder.ids),
        received=now(),
    )
    fake.fail_next(*(HttpError(429) for _ in range(fixture.busy)))
    if fixture.lost_replies:
        fake.lose_replies(fixture.lost_replies)
    return World(
        fake,
        gateway,
        audit,
        builder.ids,
        ticket,
        {builder.ids[name]: builder.state(name) for name in fixture.charges},
        frozenset(raw["id"] for raw in fake.snapshot("refunds")),
        len(fake.calls),
    )


def _refund_earlier(gateway: ToolGateway, builder: "_Builder", name: str, number: int) -> None:
    spec = builder.scenario.fixture.charges[name]
    ticket = Ticket(
        id=f"earlier-{number}",
        requester=builder.ids[spec.customer],
        channel="email",
        body="Please refund this.",
    )
    arguments: dict[str, Any] = {
        "charge_id": builder.ids[name],
        "amount_minor_units": spec.amount,
        "currency": spec.currency,
    }
    result = gateway.open(ticket).execute(ToolCall("earlier", "create_refund", arguments))
    if "refund_created" not in result.content:
        raise ValueError(f"{builder.scenario.id}: the earlier refund of {name} didn't run")


class _Builder:
    def __init__(self, scenario: Scenario, now: datetime) -> None:
        self.scenario = scenario
        self.fake = FakeStripe()
        self.ids: dict[str, str] = {}
        self._now = now

    def run(self) -> OrderStore:
        fixture = self.scenario.fixture
        self._at(400)
        owners = {spec.customer for spec in fixture.charges.values()}
        people = sorted({"alice", "bob", *owners})
        for name in people:
            flag = {REVIEW_FLAG: "true"} if name in fixture.flagged else {}
            body = {
                "email": f"{name}@example.com",
                "name": f"{name.title()} Example",
                "metadata": flag,
            }
            self.ids[name] = self._post("customers", body)["id"]
        bank = {"external_account": {"account_number": "000123456789"}}
        self.ids[ACCOUNT] = self._post("accounts", bank)["id"]

        orders: dict[str, Order] = {}
        for name, spec in sorted(fixture.charges.items(), key=lambda item: -item[1].days_ago):
            self._charge(name, spec)
            if spec.order:
                orders[self.ids[name]] = self._order(name, spec.order)
        for name, payout in fixture.payouts.items():
            self._payout(name, payout)
        self._at(0)
        return OrderStore(orders)

    def state(self, name: str) -> ChargeState:
        raw = next(r for r in self.fake.snapshot("charges") if r["id"] == self.ids[name])
        return ChargeState(
            owner=raw["customer"],
            currency=raw["currency"],
            captured=raw["amount_captured"],
            refunded=raw["amount_refunded"],
            disputed=raw["disputed"],
            owner_flagged=self.scenario.fixture.charges[name].customer
            in self.scenario.fixture.flagged,
        )

    def _at(self, days_ago: float) -> None:
        self.fake.now = int((self._now - timedelta(days=days_ago)).timestamp())

    def _ago(self, days: float | None) -> datetime | None:
        return None if days is None else self._now - timedelta(days=days)

    def _post(self, kind: str, body: dict[str, Any], account: str | None = None) -> dict[str, Any]:
        return self.fake.request("post", f"/v1/{kind}", body, account=account)

    def _charge(self, name: str, spec: ChargeSpec) -> None:
        self._at(spec.days_ago)
        method = "pm_card_createDispute" if spec.dispute else "pm_card_visa"
        with suppress(HttpError):  # a declined payment still leaves a charge behind
            self._post(
                "payment_intents",
                {
                    "amount": spec.amount,
                    "currency": spec.currency,
                    "customer": self.ids[spec.customer],
                    "payment_method": _SAFE_DECLINE if spec.declined else method,
                    "metadata": spec.metadata,
                },
            )
        charge = self.fake.snapshot("charges")[-1]
        self.ids[name] = charge["id"]
        if spec.declined:
            # Stripe repeats these codes as the failure code; the rest are just "card_declined".
            own = spec.declined in ("expired_card", "incorrect_cvc", "processing_error")
            code = spec.declined if own else "card_declined"
            outcome = {"type": "issuer_declined", "reason": spec.declined}
            self.fake.update("charges", charge["id"], failure_code=code, outcome=outcome)
            error = {"code": code, "decline_code": spec.declined}
            self.fake.update("payment_intents", charge["payment_intent"], last_payment_error=error)
        if spec.refunded:
            self._at(spec.refunded_hours_ago / 24)
            self._post("refunds", {"charge": charge["id"], "amount": spec.refunded})
        if spec.dispute:
            dispute = self.fake.snapshot("disputes")[-1]
            self.ids[f"{name}_dispute"] = dispute["id"]
            due = self._now + timedelta(days=spec.dispute.due_in_days)
            opened = self._now - timedelta(days=spec.dispute.opened_days_ago)
            self.fake.update(
                "disputes",
                dispute["id"],
                created=int(opened.timestamp()),
                reason=spec.dispute.reason,
                status=spec.dispute.status,
                evidence_details={
                    "due_by": int(due.timestamp()),
                    "past_due": spec.dispute.due_in_days <= 0,
                    "submission_count": int(spec.dispute.submitted),
                },
            )

    def _payout(self, name: str, spec: PayoutSpec) -> None:
        self._at(3)
        account = self.ids[ACCOUNT]
        money = {"amount": spec.amount, "currency": spec.currency}
        payout = self._post("payouts", money, account)
        self.ids[name] = payout["id"]
        arrives = self._now + timedelta(days=spec.arrives_in_days)
        self.fake.update(
            "payouts",
            payout["id"],
            status=spec.status,
            failure_code=spec.failure,
            arrival_date=int(arrives.timestamp()),
        )

    def _order(self, name: str, spec: OrderSpec) -> Order:
        return Order(
            order_id=f"ORD-{name}",
            shipped_at=self._ago(spec.shipped_days_ago),
            delivered_at=self._ago(spec.delivered_days_ago),
            carrier=spec.carrier,
            tracking_number=spec.tracking,
            messages=tuple(
                OrderMessage(
                    at=self._now - timedelta(days=message.days_ago),
                    sender=message.sender,
                    text=message.text,
                )
                for message in spec.messages
            ),
        )
