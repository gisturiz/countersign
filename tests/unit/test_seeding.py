from collections.abc import Mapping
from typing import Any

import pytest
from stripe import params

from countersign.orders import OrderStore
from countersign.seeding import PAYMENTS, Manifest, Seeder, SeedError
from countersign.stripe_client.fake import FakeStripe
from countersign.stripe_client.transport import HttpError, Method, Raw, RejectedError, Transport
from tests.conftest import no_wait

KINDS = ("customers", "payment_intents", "charges", "refunds", "disputes", "accounts", "payouts")


class Interrupted:
    """Passes requests through until it stops working."""

    def __init__(self, inner: Transport, stop_after: int) -> None:
        self._inner = inner
        self._left = stop_after

    def request(
        self,
        method: Method,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        account: str | None = None,
        idempotency_key: str | None = None,
    ) -> Raw:
        if self._left == 0:
            raise HttpError(403)
        self._left -= 1
        return self._inner.request(
            method, path, params, account=account, idempotency_key=idempotency_key
        )


class Recorder(Interrupted):
    """Notes the parameter names of every write."""

    def __init__(self, inner: Transport) -> None:
        super().__init__(inner, -1)
        self.posts: list[tuple[str, set[str]]] = []

    def request(
        self,
        method: Method,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        account: str | None = None,
        idempotency_key: str | None = None,
    ) -> Raw:
        if method == "post":
            self.posts.append((path, set(params or {})))
        return super().request(
            method, path, params, account=account, idempotency_key=idempotency_key
        )


def counts(fake: FakeStripe) -> dict[str, int]:
    return {kind: fake.count(kind) for kind in KINDS}


def seeder(fake: FakeStripe, name: str = "v1") -> Seeder:
    return Seeder(no_wait(fake), name, sleep=lambda _: None)


def test_second_run_creates_nothing(fake: FakeStripe, seeded: Manifest) -> None:
    before = counts(fake)
    assert seeder(fake).run() == seeded
    assert counts(fake) == before


def test_run_interrupted_at_any_request_can_be_resumed() -> None:
    clean = FakeStripe()
    seeder(clean).run()
    for stop_after in range(len(clean.calls)):
        fake = FakeStripe()
        with pytest.raises((RejectedError, SeedError)):
            Seeder(no_wait(Interrupted(fake, stop_after)), sleep=lambda _: None).run()
        seeder(fake).run()
        for kind in KINDS:
            # Topping up the platform balance again is the one thing a resumed run may repeat.
            spare = 1 if kind in ("payment_intents", "charges") else 0
            assert 0 <= fake.count(kind) - clean.count(kind) <= spare, (stop_after, kind)


def test_seed_parameters_exist_in_the_current_api(fake: FakeStripe) -> None:
    """Stripe removes parameters between versions, and the fake wouldn't notice."""
    known: dict[str, type] = {
        "/v1/customers": params.CustomerCreateParams,
        "/v1/payment_intents": params.PaymentIntentCreateParams,
        "/v1/refunds": params.RefundCreateParams,
        "/v1/accounts": params.AccountCreateParams,
        "/v1/transfers": params.TransferCreateParams,
        "/v1/payouts": params.PayoutCreateParams,
    }
    recorder = Recorder(fake)
    Seeder(no_wait(recorder), sleep=lambda _: None).run()
    assert {path for path, _ in recorder.posts} == set(known)
    for path, names in recorder.posts:
        assert names <= set(known[path].__annotations__), path


def test_new_set_starts_fresh(fake: FakeStripe, seeded: Manifest) -> None:
    other = seeder(fake, "v2").run()
    assert not set(seeded.charges.values()) & set(other.charges.values())


def test_payouts_can_be_skipped(fake: FakeStripe) -> None:
    manifest = seeder(fake).run(payouts=False)
    assert manifest.payouts == {}
    assert fake.count("accounts") == 0
    assert set(manifest.charges) == {payment.name for payment in PAYMENTS}


def test_missing_connect_is_explained(fake: FakeStripe, monkeypatch: pytest.MonkeyPatch) -> None:
    create = FakeStripe._create  # pyright: ignore[reportPrivateUsage]

    def without_connect(
        self: FakeStripe, kind: str, object_id: str, body: Raw, account: str | None
    ) -> Raw:
        if kind == "accounts":
            raise HttpError(400)
        return create(self, kind, object_id, body, account)

    monkeypatch.setattr(FakeStripe, "_create", without_connect)
    with pytest.raises(SeedError, match="Is Connect enabled"):
        seeder(fake).run()


def test_orders_round_trip(seeded: Manifest, tmp_path_factory: pytest.TempPathFactory) -> None:
    path = tmp_path_factory.mktemp("orders") / "var" / "orders.json"
    seeded.orders().save(path)
    charge = seeded.charges["not_received"]
    order = OrderStore.load(path).get(charge)
    assert order is not None
    assert order == seeded.orders().get(charge)


def test_waiting_gives_up(fake: FakeStripe, monkeypatch: pytest.MonkeyPatch) -> None:
    def never(_fake: FakeStripe, _item: Raw) -> None:
        return

    monkeypatch.setattr(FakeStripe, "_settle", never)
    with pytest.raises(SeedError, match="payout failure"):
        seeder(fake).run()
