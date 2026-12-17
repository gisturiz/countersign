"""The Stripe objects Countersign reasons about, reduced to the fields it needs.

These are strict on purpose: an unexpected shape or a live-mode object is an error.
"""

from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from countersign.domain.money import Money


def _id(prefix: str) -> str:
    return rf"^{prefix}_[A-Za-z0-9_]{{1,250}}$"


CustomerId = Annotated[str, Field(pattern=_id("cus"))]
ChargeId = Annotated[str, Field(pattern=_id("(?:ch|py)"))]
PaymentIntentId = Annotated[str, Field(pattern=_id("pi"))]
RefundId = Annotated[str, Field(pattern=_id("(?:re|pyr)"))]
DisputeId = Annotated[str, Field(pattern=_id("(?:dp|du)"))]
PayoutId = Annotated[str, Field(pattern=_id("po"))]
AccountId = Annotated[str, Field(pattern=_id("acct"))]
# Codes reach the model, so they must look like codes and can't carry free text.
Code = Annotated[str, Field(pattern=r"^[a-z0-9_]{1,64}$")]


ACTION_PATTERN = r"^[0-9a-f]{64}$"


class StripeObject(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    livemode: Literal[False]


class Customer(StripeObject):
    id: CustomerId
    flagged_for_review: bool


class Charge(StripeObject):
    id: ChargeId
    created: AwareDatetime
    customer: CustomerId | None
    payment_intent: PaymentIntentId | None
    status: Literal["succeeded", "pending", "failed"]
    amount: Money
    captured: Money
    refunded: Money
    disputed: bool
    failure_code: Code | None = None
    decline_code: Code | None = None

    @model_validator(mode="after")
    def _amounts_are_consistent(self) -> Self:
        if self.captured.exceeds(self.amount):
            raise ValueError("captured amount exceeds the charge amount")
        if self.refunded.exceeds(self.captured):
            raise ValueError("refunded amount exceeds the captured amount")
        return self


class PaymentIntent(StripeObject):
    id: PaymentIntentId
    created: AwareDatetime
    customer: CustomerId | None
    latest_charge: ChargeId | None
    status: Literal[
        "requires_payment_method",
        "requires_confirmation",
        "requires_action",
        "processing",
        "requires_capture",
        "canceled",
        "succeeded",
    ]
    amount: Money
    decline_code: Code | None = None


class Refund(BaseModel):
    """Stripe refunds carry no livemode field, so the parent charge is what proves test mode."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: RefundId
    created: AwareDatetime
    charge: ChargeId
    amount: Money
    status: Literal["pending", "requires_action", "succeeded", "failed", "canceled"]
    action: Annotated[str, Field(pattern=ACTION_PATTERN)] | None = None
    """The digest Countersign wrote when it made this refund. Used to settle unclear writes."""


class Dispute(StripeObject):
    id: DisputeId
    created: AwareDatetime
    charge: ChargeId
    amount: Money
    reason: Code
    status: Literal[
        "warning_needs_response",
        "warning_under_review",
        "warning_closed",
        "needs_response",
        "under_review",
        "appeal_needs_response",
        "appeal_under_review",
        "won",
        "lost",
        "prevented",
    ]
    evidence_due_by: AwareDatetime | None
    evidence_past_due: bool
    evidence_submitted: bool


class Payout(StripeObject):
    id: PayoutId
    created: AwareDatetime
    account: AccountId
    amount: Money
    status: Literal["paid", "pending", "in_transit", "canceled", "failed"]
    arrival_date: AwareDatetime
    failure_code: Code | None = None
