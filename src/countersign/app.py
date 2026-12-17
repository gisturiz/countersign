"""Wires the pieces together. The only module that builds both a Stripe client and a gateway."""

from collections.abc import Mapping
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
from countersign.seeding import Seeder
from countersign.stripe_client.client import StripeClient
from countersign.stripe_client.fake import FakeStripe
from countersign.stripe_client.live import LiveTransport
from countersign.stripe_client.transport import RetryingTransport

ORDERS = Path("var/orders.json")


def live_loop(settings: Settings, env: Mapping[str, str], provider: ModelProvider) -> AgentLoop:
    """Stripe test mode, using the restricted runtime key."""
    transport = RetryingTransport(LiveTransport(load_stripe_key(env)))
    orders = OrderStore.load(ORDERS) if ORDERS.exists() else OrderStore({})
    return _loop(settings, StripeClient(transport), orders, Ledger(settings.ledger), provider)


def fake_loop(settings: Settings, provider: ModelProvider) -> AgentLoop:
    """An in-memory Stripe holding the seeded fixtures. Needs no Stripe key and keeps nothing."""
    transport = RetryingTransport(FakeStripe())
    manifest = Seeder(transport).run()
    ledger = Ledger(Path(mkdtemp(prefix="countersign-")) / "ledger.sqlite")
    return _loop(settings, StripeClient(transport), manifest.orders(), ledger, provider)


def _loop(
    settings: Settings,
    stripe: StripeClient,
    orders: OrderStore,
    ledger: Ledger,
    provider: ModelProvider,
) -> AgentLoop:
    audit = AuditLog(settings.audit_log)
    engine = PolicyEngine(load_policy(settings.policy))
    gateway = ToolGateway(stripe, orders, engine, ledger, audit)
    return AgentLoop(provider, gateway, audit, settings.limits)
