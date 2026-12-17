"""Each ticket type, read end to end: loop, gateway, client, transport and fake Stripe."""

import json
from pathlib import Path

import pytest

from countersign.agent.loop import AgentLoop
from countersign.agent.providers.scripted import ScriptedProvider
from countersign.agent.types import Outcome, Ticket, ToolCall, ToolResultsMessage
from countersign.audit.log import AuditLog, verify
from countersign.gateway.gateway import ToolGateway
from countersign.seeding import Manifest
from countersign.stripe_client.client import StripeClient
from tests.fakes import calls, finish

CASES = {
    "payout": ("account_closed", ["list_payouts"], "account_closed"),
    "decline": ("declined_funds", ["list_charges", "get_charge"], "insufficient_funds"),
    "refund": ("partly_refunded", ["get_charge", "list_refunds"], "30.00 USD"),
    "dispute": (
        "not_received",
        ["get_charge", "list_disputes", "get_order_context"],
        "Example Post",
    ),
}


@pytest.mark.parametrize("kind", CASES)
def test_ticket_can_be_investigated(
    kind: str, client: StripeClient, seeded: Manifest, tmp_path: Path
) -> None:
    fixture, tools, fact = CASES[kind]
    requester = seeded.accounts[fixture] if kind == "payout" else seeded.customers["alice"]
    steps = [
        calls(
            ToolCall(
                f"c{number}",
                tool,
                {}
                if tool in ("list_payouts", "list_charges")
                else {"charge_id": seeded.charges[fixture]},
            )
        )
        for number, tool in enumerate(tools)
    ]
    provider = ScriptedProvider([*steps, calls(finish())])
    audit = tmp_path / "audit.jsonl"
    loop = AgentLoop(provider, ToolGateway(client, seeded.orders()), AuditLog(audit))
    result = loop.run(Ticket(id="T-1", requester=requester, channel="email", body="Help"))

    assert result.outcome is Outcome.RESOLVED
    seen = [
        content.content
        for message in provider.requests[-1].messages
        if isinstance(message, ToolResultsMessage)
        for _, content in message.results
    ]
    assert len(seen) == len(tools)
    assert not any("error" in json.loads(text) for text in seen)
    assert fact in "".join(seen)
    assert verify(audit).ok
