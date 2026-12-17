from typing import Any

import pytest

from countersign.domain.money import Money
from countersign.seeding import Manifest
from countersign.stripe_client.client import StripeClient
from countersign.stripe_client.fake import FakeStripe
from countersign.stripe_client.transport import (
    CardDeclinedError,
    HttpError,
    NotFoundError,
    RejectedError,
    RetryingTransport,
    UnavailableError,
    UnexpectedShapeError,
)

TIMEOUT = HttpError(None)
LIMITED = HttpError(429, "rate_limit")


def test_transient_failures_are_retried_with_growing_waits(
    fake: FakeStripe, seeded: Manifest
) -> None:
    waits: list[float] = []
    fake.fail_next(LIMITED, HttpError(500), TIMEOUT)
    client = StripeClient(RetryingTransport(fake, sleep=waits.append))
    assert client.charge(seeded.charges["small_paid"]).amount == Money(amount=4000, currency="usd")
    assert len(waits) == 3
    assert waits == sorted(waits)
    assert waits[0] > 0


def test_gives_up_after_four_attempts(
    fake: FakeStripe, seeded: Manifest, client: StripeClient
) -> None:
    fake.calls.clear()
    fake.fail_next(*[LIMITED] * 10)
    with pytest.raises(UnavailableError):
        client.charge(seeded.charges["small_paid"])
    assert len(fake.calls) == 4


@pytest.mark.parametrize(
    ("status", "error"),
    [(400, RejectedError), (401, RejectedError), (402, CardDeclinedError), (404, NotFoundError)],
)
def test_permanent_failures_are_not_retried(
    fake: FakeStripe, client: StripeClient, status: int, error: type[Exception]
) -> None:
    fake.fail_next(HttpError(status))
    with pytest.raises(error):
        client.charge("ch_1")
    assert len(fake.calls) == 1


def test_writes_need_an_idempotency_key(fake: FakeStripe) -> None:
    with pytest.raises(ValueError, match="idempotency"):
        RetryingTransport(fake).request("post", "/v1/refunds", {"charge": "ch_1"})
    assert fake.calls == []


def test_fake_replays_a_repeated_write(fake: FakeStripe, seeded: Manifest) -> None:
    body = {"charge": seeded.charges["small_paid"], "amount": 1000}
    before = fake.count("refunds")
    first = fake.request("post", "/v1/refunds", body, idempotency_key="k")
    assert fake.request("post", "/v1/refunds", body, idempotency_key="k") == first
    assert fake.count("refunds") == before + 1
    with pytest.raises(HttpError):
        fake.request("post", "/v1/refunds", body | {"amount": 1}, idempotency_key="k")


@pytest.mark.parametrize(
    "changes",
    [
        {"livemode": True},
        {"currency": "kwd"},
        {"amount": "4000"},
        {"amount_refunded": 4001},
        {"status": "brand_new"},
        {"created": None},
        {"failure_code": "Call +1 555 0100"},
    ],
)
def test_unexpected_data_is_an_error_without_values(
    fake: FakeStripe, seeded: Manifest, client: StripeClient, changes: dict[str, Any]
) -> None:
    charge = seeded.charges["small_paid"]
    fake.update("charges", charge, **changes)
    with pytest.raises(UnexpectedShapeError) as caught:
        client.charge(charge)
    assert "0100" not in str(caught.value)


def test_deleted_customer_is_not_found(
    fake: FakeStripe, seeded: Manifest, client: StripeClient
) -> None:
    fake.update("customers", seeded.customers["alice"], deleted=True)
    with pytest.raises(NotFoundError):
        client.customer(seeded.customers["alice"])


@pytest.mark.parametrize(
    ("value", "flagged"),
    [("true", True), ("yes?", True), ("", False), ("false", False), (" False ", False)],
)
def test_unclear_review_flags_restrict(
    fake: FakeStripe, seeded: Manifest, client: StripeClient, value: str, flagged: bool
) -> None:
    alice = seeded.customers["alice"]
    fake.update("customers", alice, metadata={"countersign_review": value})
    assert client.customer(alice).flagged_for_review is flagged


def test_every_page_of_refunds_is_read(
    fake: FakeStripe, seeded: Manifest, client: StripeClient
) -> None:
    charge = seeded.charges["large_paid"]
    for number in range(230):
        fake.request(
            "post", "/v1/refunds", {"charge": charge, "amount": 1}, idempotency_key=str(number)
        )
    refunds = client.all_refunds(charge)
    assert len({refund.id for refund in refunds}) == 230
