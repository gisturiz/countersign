"""Typed access to Stripe. Turns raw JSON into domain objects, or fails."""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import ValidationError

from countersign.domain.models import (
    ACTION_PATTERN,
    Charge,
    Customer,
    Dispute,
    PaymentIntent,
    Payout,
    Refund,
)
from countersign.domain.money import Money
from countersign.stripe_client.transport import (
    NotFoundError,
    Raw,
    Transport,
    UnexpectedShapeError,
    child,
)

REVIEW_FLAG = "countersign_review"
ACTION_KEY = "countersign_action"
_PAGE = 100
_MAX_PAGES = 10


@dataclass(frozen=True, slots=True)
class Page[T]:
    items: tuple[T, ...]
    has_more: bool


class StripeClient:
    def __init__(
        self, transport: Transport, *, observe: Callable[[Raw], None] = lambda _: None
    ) -> None:
        self._transport = transport
        self._observe = observe

    def observed_by(self, observe: Callable[[Raw], None]) -> "StripeClient":
        """The same client, showing every raw response to `observe` before it is reduced."""
        return StripeClient(self._transport, observe=observe)

    def customer(self, customer_id: str) -> Customer:
        raw = self._get(f"customers/{customer_id}")
        if raw.get("deleted"):
            raise NotFoundError("deleted customer")
        return _parse(_customer, raw)

    def charge(self, charge_id: str) -> Charge:
        return _parse(_charge, self._get(f"charges/{charge_id}"))

    def payment_intent(self, payment_intent_id: str) -> PaymentIntent:
        return _parse(_payment_intent, self._get(f"payment_intents/{payment_intent_id}"))

    def dispute(self, dispute_id: str) -> Dispute:
        return _parse(_dispute, self._get(f"disputes/{dispute_id}"))

    def payout(self, account_id: str, payout_id: str) -> Payout:
        raw = self._get(f"payouts/{payout_id}", account=account_id)
        return _parse(lambda r: _payout(r, account_id), raw)

    def recent_charges(self, customer_id: str, limit: int = 10) -> Page[Charge]:
        return self._recent("charges", _charge, limit, customer=customer_id)

    def recent_payouts(self, account_id: str, limit: int = 10) -> Page[Payout]:
        return self._recent("payouts", lambda r: _payout(r, account_id), limit, account=account_id)

    def all_refunds(self, charge_id: str) -> tuple[Refund, ...]:
        return self._all("refunds", _refund, charge_id)

    def all_disputes(self, charge_id: str) -> tuple[Dispute, ...]:
        return self._all("disputes", _dispute, charge_id)

    def create_refund(
        self, charge_id: str, amount: Money, *, idempotency_key: str, metadata: Mapping[str, str]
    ) -> Refund:
        """The only write. UnavailableError and UnexpectedShapeError leave the outcome unknown."""
        body = {"charge": charge_id, "amount": amount.amount, "metadata": dict(metadata)}
        raw = self._transport.request("post", "/v1/refunds", body, idempotency_key=idempotency_key)
        self._observe(raw)
        return _parse(_refund, raw)

    def _get(self, path: str, *, account: str | None = None, **params: object) -> Raw:
        raw = self._transport.request("get", f"/v1/{path}", params, account=account)
        self._observe(raw)
        return raw

    def _recent[T](
        self,
        path: str,
        convert: Callable[[Raw], T],
        limit: int,
        *,
        account: str | None = None,
        **params: object,
    ) -> Page[T]:
        raw = self._get(path, account=account, limit=limit, **params)
        return _parse(lambda r: Page(tuple(map(convert, r["data"])), bool(r["has_more"])), raw)

    def _all[T: Refund | Dispute](
        self, path: str, convert: Callable[[Raw], T], charge_id: str
    ) -> tuple[T, ...]:
        """Every item, or an error. A partial refund list would make a wrong remaining amount."""
        items: list[T] = []
        for _ in range(_MAX_PAGES):
            cursor = {"starting_after": items[-1].id} if items else {}
            page = self._recent(path, convert, _PAGE, charge=charge_id, **cursor)
            items.extend(page.items)
            if not page.has_more:
                return tuple(items)
            if not page.items:
                break
        raise UnexpectedShapeError(f"too many {path} to read safely")


def _parse[T](convert: Callable[[Raw], T], raw: Raw) -> T:
    try:
        return convert(raw)
    except ValidationError as error:
        # Field names only. Values could be personal data.
        fields = sorted({".".join(map(str, e["loc"])) or e["type"] for e in error.errors()})
        raise UnexpectedShapeError(f"unexpected Stripe data in: {', '.join(fields)}") from None
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError) as error:
        raise UnexpectedShapeError(f"unexpected Stripe data ({type(error).__name__})") from None


def _money(raw: Raw, field: str = "amount") -> Money:
    return Money(amount=raw[field], currency=raw["currency"])


def _time(value: int) -> datetime:
    return datetime.fromtimestamp(value, UTC)


def _ref(value: str | Raw | None) -> str | None:
    """An ID, or the expanded object."""
    return value["id"] if isinstance(value, dict) else value


def _customer(raw: Raw) -> Customer:
    flag = str(child(raw, "metadata").get(REVIEW_FLAG, ""))
    return Customer(
        id=raw["id"],
        livemode=raw["livemode"],
        flagged_for_review=flag.strip().lower() not in ("", "false"),  # unclear values restrict
    )


def _charge(raw: Raw) -> Charge:
    failed = raw["status"] == "failed"
    return Charge(
        id=raw["id"],
        livemode=raw["livemode"],
        created=_time(raw["created"]),
        customer=_ref(raw["customer"]),
        payment_intent=_ref(raw["payment_intent"]),
        status=raw["status"],
        amount=_money(raw),
        captured=_money(raw, "amount_captured"),
        refunded=_money(raw, "amount_refunded"),
        disputed=raw["disputed"],
        failure_code=raw["failure_code"],
        decline_code=child(raw, "outcome").get("reason") if failed else None,
    )


def _payment_intent(raw: Raw) -> PaymentIntent:
    return PaymentIntent(
        id=raw["id"],
        livemode=raw["livemode"],
        created=_time(raw["created"]),
        customer=_ref(raw["customer"]),
        latest_charge=_ref(raw["latest_charge"]),
        status=raw["status"],
        amount=_money(raw),
        decline_code=child(raw, "last_payment_error").get("decline_code"),
    )


def _refund(raw: Raw) -> Refund:
    charge = _ref(raw["charge"])
    if charge is None:
        raise ValueError
    action = str(child(raw, "metadata").get(ACTION_KEY, ""))
    return Refund(
        id=raw["id"],
        created=_time(raw["created"]),
        charge=charge,
        amount=_money(raw),
        status=raw["status"],
        action=action if re.fullmatch(ACTION_PATTERN, action) else None,
    )


def _dispute(raw: Raw) -> Dispute:
    evidence = raw["evidence_details"]
    charge = _ref(raw["charge"])
    if charge is None:
        raise ValueError
    return Dispute(
        id=raw["id"],
        livemode=raw["livemode"],
        created=_time(raw["created"]),
        charge=charge,
        amount=_money(raw),
        reason=raw["reason"],
        status=raw["status"],
        evidence_due_by=_time(evidence["due_by"]) if evidence["due_by"] else None,
        evidence_past_due=evidence["past_due"],
        evidence_submitted=evidence["submission_count"] > 0,
    )


def _payout(raw: Raw, account_id: str) -> Payout:
    return Payout(
        id=raw["id"],
        livemode=raw["livemode"],
        created=_time(raw["created"]),
        account=account_id,
        amount=_money(raw),
        status=raw["status"],
        arrival_date=_time(raw["arrival_date"]),
        failure_code=raw["failure_code"],
    )
