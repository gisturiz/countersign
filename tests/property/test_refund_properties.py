"""Random sequences of refunds, faults and time, against a Stripe that has no limits of its own.

The fake normally refuses an over-refund, which would hide a policy bug. Here it accepts anything.
"""

import tempfile
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from hypothesis import example, given, settings
from hypothesis import strategies as st

from countersign.agent.types import HookError, Ticket, ToolCall, WriteUnclearError
from countersign.audit.log import AuditLog, verify
from countersign.gateway.gateway import ToolGateway
from countersign.gateway.ledger import Ledger
from countersign.orders import OrderStore
from countersign.policy.engine import PolicyEngine
from countersign.policy.schema import parse_policy
from countersign.stripe_client.client import StripeClient
from countersign.stripe_client.fake import FakeStripe
from countersign.stripe_client.transport import HttpError, Raw
from tests.conftest import no_wait

DEFAULT = Path("policies/default.yaml").read_text()
# Wide open caps, so that only the refund arithmetic stands in the way.
LOOSE = parse_policy(
    DEFAULT.replace("max_writes: 2", "max_writes: 99").replace("max_writes: 3", "max_writes: 99")
)
CAPTURED = 1_000

type Fault = Literal["none", "lost once", "lost always", "down"]
steps = st.lists(
    st.tuples(
        st.integers(1, 3),  # ticket
        st.integers(0, 1),  # charge
        st.one_of(st.integers(1, 1_200), st.sampled_from([1, 500, 999, 1_000, 1_001])),
        st.sampled_from(["none", "none", "lost once", "lost always", "down"]),
        st.integers(0, 90),  # minutes that pass
    ),
    min_size=1,
    max_size=12,
)


class PermissiveStripe(FakeStripe):
    def _refund(self, body: Raw) -> Raw:
        charge = self._objects["charges"][body["charge"]]
        # Stripe's total lags, so the gateway has to add up the refunds itself.
        real, charge["amount_captured"] = charge["amount_captured"], 10**9
        made = super()._refund(body)
        charge["amount_captured"], charge["amount_refunded"] = real, 0
        return made

    def total(self, charge_id: str) -> int:
        refunds = self._objects["refunds"].values()
        return sum(r["amount"] for r in refunds if r["charge"] == charge_id)


@settings(max_examples=150, deadline=None)
@given(steps=steps, loose=st.booleans())
@example(steps=[(1, 0, 600, "none", 0), (2, 0, 600, "none", 0)], loose=True)
@example(steps=[(1, 0, 600, "lost always", 0), (2, 0, 400, "none", 0)], loose=True)
def test_no_sequence_refunds_more_than_was_captured(
    steps: list[tuple[int, int, int, Fault, int]], loose: bool
) -> None:
    fake = PermissiveStripe()
    transport = no_wait(fake)
    customer = transport.request("post", "/v1/customers", {}, idempotency_key="c")["id"]
    charges = [
        transport.request(
            "post",
            "/v1/payment_intents",
            {
                "amount": CAPTURED,
                "currency": "usd",
                "payment_method": "pm_card_visa",
                "customer": customer,
            },
            idempotency_key=f"p{n}",
        )["latest_charge"]
        for n in range(2)
    ]
    clock = [datetime(2026, 12, 1, tzinfo=UTC)]
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        gateway = ToolGateway(
            StripeClient(transport),
            OrderStore({}),
            PolicyEngine(LOOSE if loose else parse_policy(DEFAULT)),
            Ledger(folder / "ledger.sqlite", now=lambda: clock[0]),
            AuditLog(folder / "audit.jsonl"),
            now=lambda: clock[0],
        )
        for ticket, index, amount, fault, minutes in steps:
            clock[0] += timedelta(minutes=minutes)
            envelope = Ticket(id=f"T-{ticket}", requester=customer, channel="email", body="")
            session = gateway.open(envelope)
            if fault == "down":
                fake.fail_next(*[HttpError(503)] * 4)
            fake.lose_replies({"lost once": 1, "lost always": 4}.get(fault, 0))
            arguments = {
                "charge_id": charges[index],
                "amount_minor_units": amount,
                "currency": "usd",
            }
            with suppress(WriteUnclearError, HookError):
                session.execute(ToolCall("r", "create_refund", arguments))
            fake.lose_replies(0)
            for charge in charges:
                assert fake.total(charge) <= CAPTURED
        assert verify(folder / "audit.jsonl").ok
