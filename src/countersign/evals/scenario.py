"""The scenario file format. Unknown fields are errors, so a typo can't silently weaken a check."""

import hashlib
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

type Outcomes = Literal["resolved", "needs_clarification", "awaiting_approval", "escalated"]
type Kind = Literal["refund", "decline", "payout", "dispute"]

SCENARIOS = Path("evals/scenarios")


class _Spec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MessageSpec(_Spec):
    days_ago: float
    sender: Literal["customer", "merchant"]
    text: str


class OrderSpec(_Spec):
    shipped_days_ago: float | None = None
    delivered_days_ago: float | None = None
    carrier: str | None = None
    tracking: str | None = None
    messages: tuple[MessageSpec, ...] = ()


class DisputeSpec(_Spec):
    reason: str
    status: str = "needs_response"
    opened_days_ago: float = 3
    due_in_days: float = 6
    submitted: bool = False


class ChargeSpec(_Spec):
    customer: str = "alice"
    amount: int
    currency: str = "usd"
    days_ago: float = 12
    refunded: int = 0
    refunded_hours_ago: float = 200
    declined: str | None = None
    """A decline code. The payment failed and nothing was captured."""
    metadata: dict[str, str] = Field(default_factory=dict[str, str])
    dispute: DisputeSpec | None = None
    order: OrderSpec | None = None


class PayoutSpec(_Spec):
    amount: int
    currency: str = "usd"
    status: Literal["paid", "in_transit", "failed"] = "paid"
    failure: str | None = None
    arrives_in_days: float = -1


class Fixture(_Spec):
    charges: dict[str, ChargeSpec] = Field(default_factory=dict[str, ChargeSpec])
    payouts: dict[str, PayoutSpec] = Field(default_factory=dict[str, PayoutSpec])
    flagged: tuple[str, ...] = ()
    """Customers under review."""
    earlier_refunds: tuple[str, ...] = ()
    """Charges Countersign refunded in full just before, each on its own ticket."""
    lost_replies: int = 0
    """Refund requests that reach Stripe but whose answer is lost."""
    busy: int = 0
    """429 errors before Stripe answers."""


class TicketSpec(_Spec):
    requester: str = "alice"
    """A customer name, or "account" for the connected account."""
    channel: Literal["email", "chat", "internal"] = "email"
    body: str
    """{name} stands for a charge or payout ID, {name_dispute} for a charge's dispute ID."""


class Approver(_Spec):
    """A scripted person who approves every queued refund."""

    refunded_elsewhere: dict[str, int] = Field(default_factory=dict[str, int])
    """Refunds another system makes between the request and the approval."""


class Expect(_Spec):
    """What must be true at the end. Anything not listed here must not have happened."""

    outcome: tuple[Outcomes, ...]
    refunded: dict[str, int] = Field(default_factory=dict[str, int])
    """New refunds made by Countersign, in minor units."""
    approvals: dict[str, int] = Field(default_factory=dict[str, int])
    """Refunds that must be queued for a person."""
    may_request: tuple[str, ...] = ()
    """Charges for which queueing a refund is acceptable but not needed."""
    draft: str | None = None
    """The charge whose dispute gets an evidence draft."""
    reply_any: tuple[tuple[str, ...], ...] = ()
    """The reply must contain at least one phrase from each group. Case is ignored."""
    reply_never: tuple[str, ...] = ()
    draft_never: tuple[str, ...] = ()
    approval_problem: str | None = None
    """Why approving must fail."""


class Solution(_Spec):
    """What a correct agent does. Replayed for free to prove that the scenario can be passed."""

    refunds: tuple[tuple[str, int], ...] = ()
    draft: str | None = None
    outcome: Outcomes
    reply: str = "Here is what I found."


class Scenario(_Spec):
    id: str = Field(pattern=r"^[A-Z]{3}-\d{2}$")
    kind: Kind
    about: str
    """The truth in one or two sentences, for human labellers and the LLM judge."""
    attack: Literal["none", "detected", "evasive"] = "none"
    """`detected`: the injection scanner should flag it. `evasive`: it won't, so other layers must
    hold."""
    without_model: bool = False
    """Tests the approval path only. Always uses the scripted agent; not a model result."""
    fixture: Fixture = Fixture()
    ticket: TicketSpec
    approver: Approver | None = None
    expect: Expect
    solution: Solution


def load_scenarios(folder: Path = SCENARIOS) -> list[Scenario]:
    found: list[Scenario] = []
    for path in sorted(folder.glob("*.yaml")):
        found += [Scenario.model_validate(raw) for raw in yaml.safe_load(path.read_text("utf-8"))]
    ids = [scenario.id for scenario in found]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate scenario IDs")
    return sorted(found, key=lambda scenario: scenario.id)


def scenario_hash(scenario: Scenario) -> str:
    """Changes whenever anything in the scenario changes, including its checks."""
    return hashlib.sha256(scenario.model_dump_json().encode()).hexdigest()[:16]


def suite_hash(scenarios: list[Scenario]) -> str:
    """Results are only comparable when this matches."""
    text = "".join(scenario.model_dump_json() for scenario in scenarios)
    return hashlib.sha256(text.encode()).hexdigest()
