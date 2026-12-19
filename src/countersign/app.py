"""Wires the pieces together. The only module that builds both a Stripe client and a gateway."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import mkdtemp

from countersign.agent.loop import AgentLoop
from countersign.agent.types import ModelProvider
from countersign.audit.log import AuditLog
from countersign.config import Settings, load_stripe_key
from countersign.gateway.gateway import ToolGateway
from countersign.gateway.ledger import Ledger
from countersign.orders import OrderStore
from countersign.policy.engine import PolicyEngine
from countersign.policy.schema import load_policy
from countersign.seeding import Manifest, Seeder
from countersign.stripe_client.client import StripeClient
from countersign.stripe_client.fake import FakeStripe
from countersign.stripe_client.live import LiveTransport
from countersign.stripe_client.transport import RetryingTransport

ORDERS = Path("var/orders.json")


def live_gateway(settings: Settings, env: Mapping[str, str]) -> ToolGateway:
    """Stripe test mode, using the restricted runtime key."""
    transport = RetryingTransport(LiveTransport(load_stripe_key(env)))
    orders = OrderStore.load(ORDERS) if ORDERS.exists() else OrderStore({})
    return _gateway(settings, StripeClient(transport), orders, settings.ledger.parent)


def fake_gateway(settings: Settings) -> ToolGateway:
    """An in-memory Stripe holding the seeded fixtures. Needs no Stripe key and keeps nothing."""
    return fake_world(settings)[0]


def fake_world(settings: Settings) -> tuple[ToolGateway, FakeStripe, Manifest]:
    """The fake gateway, with the fake Stripe behind it and the IDs of the seeded objects."""
    # Paid three weeks ago and disputed last week, so the dispute is still open.
    paid_at = datetime.now(UTC) - timedelta(days=21)
    fake = FakeStripe(now=int(paid_at.timestamp()))
    transport = RetryingTransport(fake)
    manifest = Seeder(transport).run()
    opened = int((paid_at + timedelta(days=14)).timestamp())
    evidence = {"due_by": opened + 9 * 86_400, "past_due": False, "submission_count": 0}
    for dispute in manifest.disputes.values():
        fake.update("disputes", dispute, created=opened, evidence_details=evidence)
    folder = Path(mkdtemp(prefix="countersign-"))
    settings = replace(settings, ledger=folder / "ledger.sqlite")
    gateway = _gateway(settings, StripeClient(transport), manifest.orders(paid_at), folder)
    return gateway, fake, manifest


def agent_loop(settings: Settings, gateway: ToolGateway, provider: ModelProvider) -> AgentLoop:
    return AgentLoop(provider, gateway, gateway.audit, settings.limits)


def _gateway(
    settings: Settings, stripe: StripeClient, orders: OrderStore, folder: Path
) -> ToolGateway:
    return ToolGateway(
        stripe,
        orders,
        PolicyEngine(load_policy(settings.policy)),
        Ledger(settings.ledger),
        AuditLog(settings.audit_log),
        drafts=folder / "drafts",
    )
