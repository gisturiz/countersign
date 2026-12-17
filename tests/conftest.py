from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from countersign.agent.types import Ticket, ToolCall, ToolResult
from countersign.audit.log import AuditLog, AuditRecord
from countersign.gateway.gateway import GatewaySession, ToolGateway
from countersign.gateway.ledger import Ledger
from countersign.policy.engine import PolicyEngine
from countersign.policy.schema import load_policy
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


@dataclass
class Desk:
    """A gateway over the fake Stripe, with a clock the test controls."""

    gateway: ToolGateway
    ids: Manifest
    folder: Path
    now: datetime

    def open(self, who: str = "alice", body: str = "", ticket_id: str = "T-1") -> GatewaySession:
        requester = {**self.ids.customers, **self.ids.accounts}.get(who, who)
        ticket = Ticket(id=ticket_id, requester=requester, channel="email", body=body)
        return self.gateway.open(ticket)

    def records(self, kind: str) -> list[AuditRecord]:
        lines = (self.folder / "audit.jsonl").read_text().splitlines()
        found = [AuditRecord.model_validate_json(line) for line in lines]
        return [record for record in found if record.kind == kind]

    def later(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def desk(client: StripeClient, seeded: Manifest, tmp_path: Path) -> Desk:
    made: list[Desk] = []

    def now() -> datetime:
        return made[0].now

    gateway = ToolGateway(
        client,
        seeded.orders(),
        PolicyEngine(load_policy(Path("policies/default.yaml"))),
        Ledger(tmp_path / "ledger.sqlite", now=now),
        AuditLog(tmp_path / "audit.jsonl"),
        drafts=tmp_path / "drafts",
        now=now,
    )
    # The fake's clock starts at 1,790,000,000. A week later, seeded refunds aren't recent.
    start = datetime.fromtimestamp(1_790_000_000, UTC) + timedelta(days=7)
    made.append(Desk(gateway, seeded, tmp_path, start))
    return made[0]


def refund(
    session: GatewaySession, charge_id: str, amount: int, currency: str = "usd"
) -> ToolResult:
    arguments: dict[str, Any] = {
        "charge_id": charge_id,
        "amount_minor_units": amount,
        "currency": currency,
    }
    return session.execute(ToolCall("r", "create_refund", arguments))


def no_wait(inner: Transport) -> RetryingTransport:
    return RetryingTransport(inner, sleep=lambda _: None)
