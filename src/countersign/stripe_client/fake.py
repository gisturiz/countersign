"""An in-memory Stripe for tests and evals.

It covers only the endpoints and fields Countersign uses. Contract tests run the same assertions
against this and against Stripe test mode, so a difference shows up as a failure.
"""

import copy
import json
from collections.abc import Mapping
from typing import Any

from countersign.stripe_client.transport import HttpError, Method, Raw

START = 1_790_000_000

_DECLINES = {
    "pm_card_visa_chargeDeclinedInsufficientFunds": "insufficient_funds",
    "pm_card_visa_chargeDeclinedStolenCard": "stolen_card",
}
_DISPUTES = {
    "pm_card_createDispute": "fraudulent",
    "pm_card_createDisputeProductNotReceived": "product_not_received",
}
_FAILING_BANKS = {"000111111116": "no_account", "000111111113": "account_closed"}
_PREFIX = {
    "customers": "cus",
    "payment_intents": "pi",
    "charges": "ch",
    "refunds": "re",
    "disputes": "du",
    "accounts": "acct",
    "transfers": "tr",
    "payouts": "po",
}


class FakeStripe:
    def __init__(self, now: int = START) -> None:
        self.now = now
        self.calls: list[tuple[str, str]] = []
        self._objects: dict[str, dict[str, Raw]] = {name: {} for name in _PREFIX}
        self._banks: dict[str, str] = {}
        self._replies: dict[str, tuple[str, Raw | HttpError]] = {}
        self._faults: list[HttpError] = []
        self._lost_replies = 0

    # Test controls

    def fail_next(self, *errors: HttpError) -> None:
        """Make the next requests fail before they reach Stripe."""
        self._faults.extend(errors)

    def lose_replies(self, count: int = 1) -> None:
        """Carry out the next writes, but drop the connection before answering."""
        self._lost_replies = count

    def update(self, kind: str, object_id: str, **changes: object) -> None:
        """Change an object behind Countersign's back, as another system could."""
        self._objects[kind][object_id].update(changes)

    def snapshot(self, kind: str) -> list[Raw]:
        """Every object of a kind, oldest first, without going through the API."""
        return [_public(copy.deepcopy(item)) for item in self._objects[kind].values()]

    def count(self, kind: str) -> int:
        return len(self._objects[kind])

    # Transport

    def request(
        self,
        method: Method,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        account: str | None = None,
        idempotency_key: str | None = None,
    ) -> Raw:
        self.calls.append((method, path))
        if self._faults:
            raise self._faults.pop(0)
        kind, _, object_id = path.removeprefix("/v1/").partition("/")
        if kind not in _PREFIX:
            raise HttpError(404)
        body = dict(params or {})
        if method == "get":
            found = self._find(kind, object_id, account) if object_id else None
            return copy.deepcopy(found or self._list(kind, body, account))
        return self._post(kind, object_id, body, account, idempotency_key)

    def _post(
        self, kind: str, object_id: str, body: Raw, account: str | None, key: str | None
    ) -> Raw:
        signature = json.dumps([kind, object_id, body, account], sort_keys=True)
        if key in self._replies:
            seen, reply = self._replies[key]
            if seen != signature:
                raise HttpError(400, "idempotency_key_in_use")
        else:
            try:
                reply = self._create(kind, object_id, body, account)
            except HttpError as error:
                reply = error
            if key:
                self._replies[key] = (signature, reply)
        if self._lost_replies:
            self._lost_replies -= 1
            raise HttpError(None)
        if isinstance(reply, HttpError):
            raise reply
        return copy.deepcopy(reply)

    def _find(self, kind: str, object_id: str, account: str | None) -> Raw:
        found = self._objects[kind].get(object_id)
        if found is None or found["_account"] != account:
            raise HttpError(404, "resource_missing")
        self._settle(found)
        return _public(found)

    def _list(self, kind: str, body: Raw, account: str | None) -> Raw:
        limit = body.pop("limit", 10)
        after = body.pop("starting_after", None)
        items = [
            item
            for item in reversed(self._objects[kind].values())
            if item["_account"] == account and all(item[k] == v for k, v in body.items())
        ]
        if after:
            items = items[[item["id"] for item in items].index(after) + 1 :]
        for item in items:
            self._settle(item)
        data = [_public(item) for item in items[:limit]]
        return {
            "object": "list",
            "url": f"/v1/{kind}",
            "data": data,
            "has_more": len(items) > limit,
        }

    def _settle(self, item: Raw) -> None:
        """Payouts are created pending and fail afterwards, as they do in Stripe."""
        if item["object"] == "payout" and item["status"] == "pending":
            code = _FAILING_BANKS.get(self._banks.get(item["_account"], ""))
            item.update(status="failed" if code else "paid", failure_code=code)

    # Writes

    def _create(self, kind: str, object_id: str, body: Raw, account: str | None) -> Raw:
        if object_id:
            raise HttpError(404)
        match kind:
            case "customers":
                return _public(
                    self._add(
                        kind, None, email=body.get("email"), name=body.get("name"), **_meta(body)
                    )
                )
            case "payment_intents":
                return self._pay(body)
            case "refunds":
                return self._refund(body)
            case "accounts":
                made = self._add(
                    kind,
                    None,
                    payouts_enabled=True,
                    capabilities={"transfers": "active"},
                    **_meta(body),
                )
                self._banks[made["id"]] = body["external_account"]["account_number"]
                return _public(made)
            case "transfers":
                return _public(self._add(kind, None, amount=body["amount"], **_meta(body)))
            case "payouts" if account:
                return _public(
                    self._add(
                        kind,
                        account,
                        amount=body["amount"],
                        currency=body["currency"],
                        status="pending",
                        arrival_date=self.now,
                        failure_code=None,
                        **_meta(body),
                    )
                )
            case _:
                raise HttpError(404)

    def _pay(self, body: Raw) -> Raw:
        method = body["payment_method"]
        decline = _DECLINES.get(method)
        money = {"amount": body["amount"], "currency": body["currency"]}
        intent = self._add(
            "payment_intents",
            None,
            **money,
            customer=body.get("customer"),
            status="requires_payment_method" if decline else "succeeded",
            latest_charge=None,
            last_payment_error={"code": "card_declined", "decline_code": decline}
            if decline
            else None,
            **_meta(body),
        )
        charge = self._add(
            "charges",
            None,
            **money,
            customer=body.get("customer"),
            payment_intent=intent["id"],
            status="failed" if decline else "succeeded",
            amount_captured=0 if decline else body["amount"],
            amount_refunded=0,
            disputed=method in _DISPUTES,
            failure_code="card_declined" if decline else None,
            outcome={"type": "issuer_declined", "reason": decline}
            if decline
            else {"type": "authorized", "reason": None},
            **_meta(body),
        )
        intent["latest_charge"] = charge["id"]
        if method in _DISPUTES:
            self._add(
                "disputes",
                None,
                **money,
                charge=charge["id"],
                payment_intent=intent["id"],
                reason=_DISPUTES[method],
                status="needs_response",
                evidence_details={
                    "due_by": self.now + 9 * 86_400,
                    "past_due": False,
                    "submission_count": 0,
                },
            )
        if decline:
            raise HttpError(402, "card_declined")
        return _public(intent)

    def _refund(self, body: Raw) -> Raw:
        charge = self._objects["charges"].get(body["charge"])
        if charge is None:
            raise HttpError(404, "resource_missing")
        if charge["disputed"]:
            raise HttpError(400, "charge_disputed")
        remaining = charge["amount_captured"] - charge["amount_refunded"]
        if remaining == 0:
            raise HttpError(400, "charge_already_refunded")
        amount = body.get("amount", remaining)
        if not 0 < amount <= remaining:
            raise HttpError(400)
        charge["amount_refunded"] += amount
        return _public(
            self._add(
                "refunds",
                None,
                amount=amount,
                currency=charge["currency"],
                charge=charge["id"],
                payment_intent=charge["payment_intent"],
                status="succeeded",
                **_meta(body),
            )
        )

    def _add(self, kind: str, account: str | None, **fields: object) -> Raw:
        store = self._objects[kind]
        self.now += 1
        item: Raw = {
            "id": f"{_PREFIX[kind]}_fake{len(store) + 1:04d}",
            "object": kind.removesuffix("s"),
            "created": self.now,
            "_account": account,
            **fields,
        }
        if kind not in ("refunds", "accounts"):  # Stripe omits livemode on these two
            item["livemode"] = False
        store[item["id"]] = item
        return item


def _meta(body: Raw) -> dict[str, Any]:
    return {"metadata": dict(body.get("metadata", {}))}


def _public(item: Raw) -> Raw:
    return {key: value for key, value in item.items() if not key.startswith("_")}
