import pytest

from countersign.seeding import Manifest, Seeder
from countersign.stripe_client.client import StripeClient
from countersign.stripe_client.fake import FakeStripe
from countersign.stripe_client.transport import RetryingTransport, Transport


@pytest.fixture
def fake() -> FakeStripe:
    return FakeStripe()


@pytest.fixture
def seeded(fake: FakeStripe) -> Manifest:
    """Fixtures created in the fake by the same code that seeds Stripe."""
    return Seeder(no_wait(fake), sleep=lambda _: None).run()


@pytest.fixture
def client(fake: FakeStripe) -> StripeClient:
    return StripeClient(no_wait(fake))


def no_wait(inner: Transport) -> RetryingTransport:
    return RetryingTransport(inner, sleep=lambda _: None)
