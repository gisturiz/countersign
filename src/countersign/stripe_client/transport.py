"""The seam between Countersign and Stripe: one HTTP-shaped method.

The live and fake backends both sit below this seam, so retries, pagination and mapping are the same
code in tests and against Stripe.
"""

import random
import time
from collections.abc import Callable, Mapping
from typing import Any, Literal, Protocol

type Raw = dict[str, Any]
type Method = Literal["get", "post"]


def child(raw: Raw, name: str) -> Raw:
    """A nested object, or {} when Stripe sends null. A missing field is a KeyError."""
    value: Raw | None = raw[name]
    return value or {}


class Transport(Protocol):
    def request(
        self,
        method: Method,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        account: str | None = None,
        idempotency_key: str | None = None,
    ) -> Raw:
        """Make one attempt. Raises HttpError on any failure."""
        ...


class HttpError(Exception):
    """One failed attempt. Carries codes only, because Stripe's messages can quote input."""

    def __init__(
        self,
        status: int | None,
        code: str | None = None,
        permission: str | None = None,
        param: str | None = None,
    ) -> None:
        super().__init__(f"status={status} code={code} permission={permission} param={param}")
        self.status = status
        """None when no response arrived, so the outcome is unknown."""
        self.code = code
        self.permission = permission
        """The restricted-key permission Stripe says is missing, if any."""
        self.param = param
        """The name of the rejected parameter, if any. Never its value."""


class StripeError(Exception):
    """Base class for failures after retries."""


class NotFoundError(StripeError):
    pass


class CardDeclinedError(StripeError):
    pass


class RejectedError(StripeError):
    """Stripe refused the request. Retrying won't help."""


class UnavailableError(StripeError):
    """Stripe kept failing. For a write, the outcome is unknown and must be reconciled."""


class UnexpectedShapeError(StripeError):
    """Stripe returned something Countersign doesn't understand, or a live-mode object."""


class RetryingTransport:
    """Adds retries with backoff, and refuses any write without an idempotency key."""

    def __init__(
        self,
        inner: Transport,
        *,
        attempts: int = 4,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._inner = inner
        self._attempts = attempts
        self._sleep = sleep

    def request(
        self,
        method: Method,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        account: str | None = None,
        idempotency_key: str | None = None,
    ) -> Raw:
        if method == "post" and not idempotency_key:
            raise ValueError("every write needs an idempotency key")
        last: HttpError | None = None
        for attempt in range(self._attempts):
            if attempt:
                ceiling = min(8.0, 0.5 * 2**attempt)
                self._sleep(random.uniform(ceiling / 2, ceiling))  # noqa: S311 - jitter
            try:
                return self._inner.request(
                    method, path, params, account=account, idempotency_key=idempotency_key
                )
            except HttpError as error:
                if not _is_transient(error):
                    raise _permanent(error) from error
                last = error
        raise UnavailableError(str(last)) from last


def _is_transient(error: HttpError) -> bool:
    return error.status is None or error.status in (409, 429) or error.status >= 500


def _permanent(error: HttpError) -> StripeError:
    if error.status == 404:
        return NotFoundError(str(error))
    if error.status == 402:
        return CardDeclinedError(str(error))
    return RejectedError(str(error))
