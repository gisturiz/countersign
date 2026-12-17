"""The real Stripe API, in test mode."""

import re
from collections.abc import Mapping
from typing import Any

import stripe

from countersign.config import StripeTestKey
from countersign.stripe_client.transport import HttpError, Method, Raw

_PERMISSION = re.compile(r"\brak_[a-z_]+\b")


class LiveTransport:
    def __init__(self, key: StripeTestKey, *, api_base: str = "https://api.stripe.com") -> None:
        # Retries are ours (RetryingTransport), so that live and fake behave the same.
        self._client = stripe.StripeClient(
            key.reveal(),
            max_network_retries=0,
            http_client=stripe.RequestsClient(timeout=(5, 20)),
            base_addresses={"api": api_base},
        )

    def request(
        self,
        method: Method,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        account: str | None = None,
        idempotency_key: str | None = None,
    ) -> Raw:
        options: dict[str, Any] = dict(params or {})
        if account:
            options["stripe_account"] = account
        if idempotency_key:
            options["idempotency_key"] = idempotency_key
        try:
            response = self._client.raw_request(  # pyright: ignore[reportUnknownMemberType]
                method, path, **options
            )
        except stripe.StripeError as error:
            found = _PERMISSION.search(str(error))
            # `from None`: the SDK's message and body can contain request data.
            raise HttpError(error.http_status, _code(error), found and found[0]) from None
        data: Any = response.data
        return data


def _code(error: stripe.StripeError) -> str | None:
    """Read the code from the body: the SDK fills in `error.code` only for some error types."""
    body: Any = error.json_body
    try:
        code = body["error"]["code"]
    except (KeyError, TypeError):
        return None
    return code if isinstance(code, str) else None
