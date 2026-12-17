"""The same assertions against the fake and against Stripe test mode.

The live half needs STRIPE_API_KEY and the output of scripts/seed_fixtures.py:
    uv run --env-file .env pytest -m live
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from countersign.config import load_settings, load_stripe_key
from countersign.domain.models import Charge
from countersign.domain.money import Money
from countersign.seeding import Manifest, Seeder
from countersign.stripe_client.client import StripeClient
from countersign.stripe_client.fake import FakeStripe
from countersign.stripe_client.live import LiveTransport
from countersign.stripe_client.transport import (
    HttpError,
    NotFoundError,
    RejectedError,
    RetryingTransport,
    Transport,
)

MANIFEST = Path("var/fixtures.json")


@dataclass(frozen=True)
class Backend:
    transport: Transport
    client: StripeClient
    ids: Manifest


@pytest.fixture(scope="module", params=["fake", pytest.param("live", marks=pytest.mark.live)])
def backend(request: pytest.FixtureRequest) -> Backend:
    if request.param == "fake":
        transport: Transport = FakeStripe()
        ids = Seeder(RetryingTransport(transport), sleep=lambda _: None).run()
    else:
        load_settings(os.environ)
        transport = LiveTransport(load_stripe_key(os.environ))
        ids = Manifest(**json.loads(MANIFEST.read_text()))
    return Backend(transport, StripeClient(RetryingTransport(transport)), ids)


def charge(backend: Backend, name: str) -> Charge:
    return backend.client.charge(backend.ids.charges[name])


def test_customers(backend: Backend) -> None:
    assert not backend.client.customer(backend.ids.customers["alice"]).flagged_for_review
    assert backend.client.customer(backend.ids.customers["flagged"]).flagged_for_review


def test_paid_charge(backend: Backend) -> None:
    item = charge(backend, "large_paid")
    assert item.customer == backend.ids.customers["alice"]
    assert (item.status, item.captured.amount, item.refunded.amount) == ("succeeded", 25000, 0)
    assert item.decline_code is None


def test_zero_decimal_charge(backend: Backend) -> None:
    assert str(charge(backend, "jpy_paid").amount) == "20,000 JPY"


def test_partial_refund(backend: Backend) -> None:
    item = charge(backend, "partly_refunded")
    assert item.refunded.amount == 3000
    refunds = backend.client.all_refunds(item.id)
    assert [(r.amount.amount, r.status) for r in refunds] == [(3000, "succeeded")]


@pytest.mark.parametrize(
    ("name", "code"),
    [("declined_funds", "insufficient_funds"), ("declined_stolen", "stolen_card")],
)
def test_declines(backend: Backend, name: str, code: str) -> None:
    item = charge(backend, name)
    assert (item.status, item.failure_code, item.decline_code) == ("failed", "card_declined", code)
    assert item.captured.amount == 0
    intent = backend.client.payment_intent(backend.ids.payment_intents[name])
    assert (intent.status, intent.decline_code) == ("requires_payment_method", code)
    assert intent.latest_charge == item.id


def test_dispute(backend: Backend) -> None:
    item = charge(backend, "not_received")
    assert item.disputed
    (listed,) = backend.client.all_disputes(item.id)
    dispute = backend.client.dispute(backend.ids.disputes["not_received"])
    assert listed == dispute
    assert (dispute.reason, dispute.status) == ("product_not_received", "needs_response")
    assert dispute.evidence_due_by is not None
    assert not dispute.evidence_past_due
    assert not dispute.evidence_submitted


def test_recent_charges_include_declines_newest_first(backend: Backend) -> None:
    page = backend.client.recent_charges(backend.ids.customers["alice"])
    found = [item.id for item in page.items]
    assert backend.ids.charges["declined_stolen"] in found
    assert backend.ids.charges["bobs_charge"] not in found
    times = [item.created for item in page.items]
    assert times == sorted(times, reverse=True)
    assert backend.client.recent_charges(backend.ids.customers["alice"], limit=2).has_more


def test_missing_objects(backend: Backend) -> None:
    for read in (
        lambda: backend.client.charge("ch_doesnotexist"),
        lambda: backend.client.customer("cus_doesnotexist"),
        lambda: backend.client.dispute("du_doesnotexist"),
    ):
        with pytest.raises(NotFoundError):
            read()


def test_failed_payout(backend: Backend) -> None:
    if not backend.ids.payouts:
        pytest.skip("seeded with --no-payouts")
    account = backend.ids.accounts["account_closed"]
    payout = backend.client.payout(account, backend.ids.payouts["account_closed"])
    assert (payout.status, payout.failure_code) == ("failed", "account_closed")
    assert backend.client.recent_payouts(account).items == (payout,)


def test_refund_write_is_idempotent(backend: Backend) -> None:
    charge_id = backend.ids.charges.get("refund_probe")
    if charge_id is None:
        pytest.skip("seeded before M3; run scripts/seed_fixtures.py again")
    before = backend.client.charge(charge_id).refunded.amount
    digest = os.urandom(32).hex()
    key, amount = f"contract-{digest}", Money(amount=100, currency="usd")
    made = [
        backend.client.create_refund(
            charge_id, amount, idempotency_key=key, metadata={"countersign_action": digest}
        )
        for _ in range(2)
    ]
    assert made[0].id == made[1].id
    assert (made[0].charge, made[0].amount) == (charge_id, amount)
    # Reconciliation depends on finding a refund by its digest.
    found = [r.id for r in backend.client.all_refunds(charge_id) if r.action == digest]
    assert found == [made[0].id]
    assert backend.client.charge(charge_id).refunded.amount == before + 100


def test_over_refund_is_refused(backend: Backend) -> None:
    with pytest.raises(RejectedError):
        backend.client.create_refund(
            backend.ids.charges["fully_refunded"],
            Money(amount=100, currency="usd"),
            idempotency_key=os.urandom(8).hex(),
            metadata={},
        )


@pytest.mark.live
@pytest.mark.parametrize("backend", ["live"], indirect=True)
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/disputes/{dispute}", {"submit": False, "metadata": {"probe": "1"}}),
        ("/v1/customers", {"email": "probe@example.com"}),
        (
            "/v1/payment_intents",
            {"amount": 100, "currency": "usd", "allowed_payment_method_types": ["card"]},
        ),
    ],
    ids=["dispute evidence", "customers", "payments"],
)
def test_runtime_key_cannot_make_other_writes(
    backend: Backend, path: str, body: dict[str, Any]
) -> None:
    """Checks the restricted key itself, not our code. An unrestricted key fails this test."""
    target = path.format(dispute=backend.ids.disputes["disputed"])
    with pytest.raises(HttpError) as caught:
        backend.transport.request("post", target, body, idempotency_key=os.urandom(16).hex())
    assert caught.value.status in (401, 403)
