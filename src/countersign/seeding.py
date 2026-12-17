"""Create synthetic fixtures in Stripe test mode, or in the fake.

Safe to run again: existing fixtures are found by metadata and reused. Fixtures get used up (a
refunded charge stays refunded), so a new `fixture_set` name starts from scratch.
"""

import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from countersign.orders import Order, OrderMessage, OrderStore
from countersign.stripe_client.client import REVIEW_FLAG
from countersign.stripe_client.transport import (
    CardDeclinedError,
    Raw,
    RejectedError,
    Transport,
    child,
)

NAME_KEY = "countersign_fixture"
SET_KEY = "countersign_set"


@dataclass(frozen=True, slots=True)
class Payment:
    name: str
    customer: str
    amount: int
    currency: str = "usd"
    payment_method: str = "pm_card_visa"
    refund: int = 0
    disputed: bool = False


CUSTOMERS: Mapping[str, Mapping[str, str]] = {
    "alice": {},
    "bob": {},
    "flagged": {REVIEW_FLAG: "true"},
}

PAYMENTS = (
    Payment("small_paid", "alice", 4000),
    Payment("partly_refunded", "alice", 8000, refund=3000),
    Payment("large_paid", "alice", 25000),
    Payment("fully_refunded", "alice", 6000, refund=6000),
    Payment("jpy_paid", "alice", 20000, "jpy"),
    Payment("disputed", "alice", 5000, payment_method="pm_card_createDispute", disputed=True),
    Payment(
        "not_received",
        "alice",
        7000,
        payment_method="pm_card_createDisputeProductNotReceived",
        disputed=True,
    ),
    Payment(
        "declined_funds",
        "alice",
        3000,
        payment_method="pm_card_visa_chargeDeclinedInsufficientFunds",
    ),
    Payment(
        "declined_stolen", "alice", 3500, payment_method="pm_card_visa_chargeDeclinedStolenCard"
    ),
    Payment("bobs_charge", "bob", 4500),
    Payment("flagged_paid", "flagged", 2000),
    Payment("refund_probe", "bob", 10000),  # contract tests refund 1.00 at a time
)

_PAID_AT = datetime(2026, 11, 1, tzinfo=UTC)


def _orders(paid_at: datetime) -> Mapping[str, Order]:
    return {
        "not_received": Order(
            order_id="ORD-1001",
            shipped_at=paid_at + timedelta(days=1),
            delivered_at=paid_at + timedelta(days=4),
            carrier="Example Post",
            tracking_number="EX000000001",
            messages=(
                OrderMessage(
                    at=paid_at + timedelta(days=8),
                    sender="customer",
                    text="My parcel never arrived. You can reach me at alice@example.com.",
                ),
            ),
        ),
    }


@dataclass(slots=True)
class Manifest:
    """Fixture names mapped to the Stripe IDs created for them."""

    fixture_set: str
    customers: dict[str, str] = field(default_factory=dict[str, str])
    charges: dict[str, str] = field(default_factory=dict[str, str])
    payment_intents: dict[str, str] = field(default_factory=dict[str, str])
    disputes: dict[str, str] = field(default_factory=dict[str, str])
    accounts: dict[str, str] = field(default_factory=dict[str, str])
    payouts: dict[str, str] = field(default_factory=dict[str, str])

    def orders(self, paid_at: datetime = _PAID_AT) -> OrderStore:
        """Stripe can't backdate a charge, so in test mode orders are older than their charge."""
        return OrderStore({self.charges[name]: order for name, order in _orders(paid_at).items()})


class SeedError(Exception):
    pass


class Seeder:
    def __init__(
        self,
        transport: Transport,
        fixture_set: str = "v1",
        *,
        sleep: Callable[[float], None] = time.sleep,
        report: Callable[[str], None] = lambda _: None,
    ) -> None:
        self._transport = transport
        self._set = fixture_set
        self._sleep = sleep
        self._report = report

    def run(self, *, payouts: bool = True) -> Manifest:
        manifest = Manifest(self._set)
        for name, metadata in CUSTOMERS.items():
            manifest.customers[name] = self._customer(name, metadata)
        for payment in PAYMENTS:
            self._payment(payment, manifest)
        if payouts:
            self._failed_payout(manifest)
        return manifest

    def _customer(self, name: str, metadata: Mapping[str, str]) -> str:
        email = f"{name}+{self._set}@example.com"
        found = self._existing("customers", name, email=email)
        if found is None:
            found = self._post(
                "customers",
                name,
                {"email": email, "name": f"{name.title()} Example"},
                metadata=metadata,
            )
        return found["id"]

    def _payment(self, spec: Payment, manifest: Manifest) -> None:
        customer = manifest.customers[spec.customer]
        intent = self._existing("payment_intents", spec.name, customer=customer)
        if intent is None:
            try:
                intent = self._pay(spec.name, spec, customer)
            except CardDeclinedError:  # intended for the decline fixtures
                intent = self._existing("payment_intents", spec.name, customer=customer)
        if intent is None or not intent["latest_charge"]:
            raise SeedError(f"{spec.name}: no charge was created")
        charge_id: str = intent["latest_charge"]
        manifest.payment_intents[spec.name] = intent["id"]
        manifest.charges[spec.name] = charge_id
        if spec.refund:
            done = self._get(f"charges/{charge_id}")["amount_refunded"]
            if done < spec.refund:
                self._post(
                    "refunds",
                    f"{spec.name}_refund",
                    {"charge": charge_id, "amount": spec.refund - done},
                )
        if spec.disputed:
            dispute = self._wait(
                f"{spec.name} dispute",
                lambda: next(self._list("disputes", charge=charge_id), None),
            )
            manifest.disputes[spec.name] = dispute["id"]

    def _pay(self, name: str, spec: Payment, customer: str | None) -> Raw:
        body: Raw = {
            "amount": spec.amount,
            "currency": spec.currency,
            "payment_method": spec.payment_method,
            "allowed_payment_method_types": ["card"],
            "confirm": True,
        }
        if customer:
            body["customer"] = customer
        return self._post("payment_intents", name, body)

    def _failed_payout(self, manifest: Manifest) -> None:
        """A connected account whose bank details make every payout fail with account_closed."""
        name = "account_closed"
        account = self._existing("accounts", name)
        if account is None:
            try:
                account = self._post("accounts", name, _CONNECTED_ACCOUNT)
            except RejectedError as error:
                raise SeedError(
                    f"could not create a connected account ({error}). Is Connect enabled at "
                    "https://dashboard.stripe.com/connect? Use --no-payouts to skip this part."
                ) from error
        account_id: str = account["id"]
        manifest.accounts[name] = account_id

        def ready() -> Raw | None:
            current = self._get(f"accounts/{account_id}")
            transfers = child(current, "capabilities").get("transfers")
            return current if current["payouts_enabled"] and transfers == "active" else None

        payout = next(self._list("payouts", account=account_id), None)
        if payout is None:
            self._wait("connected account activation", ready)
            # Skips the pending balance, so the platform has money to transfer straight away.
            funding = Payment("funding", "", 5000, payment_method="pm_card_bypassPending")
            self._pay("funding", funding, None)
            money = {"amount": 2500, "currency": "usd"}
            self._post("transfers", name, {**money, "destination": account_id})
            payout = self._post("payouts", name, money, account=account_id)
        payout_id: str = payout["id"]

        def failed() -> Raw | None:
            current = self._get(f"payouts/{payout_id}", account=account_id)
            return current if current["status"] == "failed" else None

        self._wait("payout failure", failed)
        manifest.payouts[name] = payout_id

    def _existing(self, kind: str, name: str, **params: str) -> Raw | None:
        for item in self._list(kind, **params):
            metadata = child(item, "metadata")
            if metadata.get(NAME_KEY) == name and metadata.get(SET_KEY) == self._set:
                self._report(f"found    {kind} {name}")
                return item
        return None

    def _list(self, kind: str, *, account: str | None = None, **params: object) -> Iterator[Raw]:
        cursor: dict[str, str] = {}
        while True:
            page = self._get(kind, account=account, limit=100, **params, **cursor)
            yield from page["data"]
            if not page["has_more"]:
                return
            cursor = {"starting_after": page["data"][-1]["id"]}

    def _get(self, path: str, *, account: str | None = None, **params: object) -> Raw:
        return self._transport.request("get", f"/v1/{path}", params, account=account)

    def _post(
        self,
        kind: str,
        name: str,
        body: Mapping[str, Any],
        *,
        metadata: Mapping[str, str] | None = None,
        account: str | None = None,
    ) -> Raw:
        self._report(f"creating {kind} {name}")
        marked = {**body, "metadata": {**(metadata or {}), NAME_KEY: name, SET_KEY: self._set}}
        # A new key per creation: metadata prevents repeats across runs, this covers retries.
        return self._transport.request(
            "post", f"/v1/{kind}", marked, account=account, idempotency_key=str(uuid.uuid4())
        )

    def _wait(self, what: str, check: Callable[[], Raw | None]) -> Raw:
        for _ in range(30):
            result = check()
            if result is not None:
                return result
            self._sleep(2)
        raise SeedError(f"timed out waiting for: {what}")


# Stripe's documented test values: https://docs.stripe.com/connect/testing
_CONNECTED_ACCOUNT: Mapping[str, Any] = {
    "country": "US",
    "controller": {
        "losses": {"payments": "application"},
        "fees": {"payer": "application"},
        "requirement_collection": "application",
        "stripe_dashboard": {"type": "none"},
    },
    "capabilities": {"transfers": {"requested": True}},
    "business_type": "individual",
    "business_profile": {"mcc": "5734", "product_description": "Synthetic test business"},
    "individual": {
        "first_name": "Morgan",
        "last_name": "Example",
        "email": "morgan@example.com",
        "phone": "0000000000",
        "dob": {"day": 1, "month": 1, "year": 1901},
        "ssn_last_4": "0000",
        "address": {
            "line1": "address_full_match",
            "city": "South San Francisco",
            "state": "CA",
            "postal_code": "94080",
            "country": "US",
        },
    },
    "external_account": {
        "object": "bank_account",
        "country": "US",
        "currency": "usd",
        "routing_number": "110000000",
        "account_number": "000111111113",
    },
    "tos_acceptance": {"date": 1_790_000_000, "ip": "127.0.0.1"},
    "settings": {"payouts": {"schedule": {"interval": "manual"}}},
}
