"""What every real provider does the same way."""

from collections.abc import Callable

_ATTEMPTS = 3


class ProviderError(Exception):
    """The model's answer can't be used."""


def send_with_retries[T](
    send: Callable[[float], T],
    is_transient: Callable[[Exception], bool],
    *,
    seconds: float,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> T:
    """Call `send(seconds_left)`, retrying transient errors until the ticket's time runs out.

    The SDKs' own retries are turned off because they could outlast that deadline.
    """
    deadline = clock() + seconds
    for attempt in range(_ATTEMPTS):
        try:
            return send(max(1.0, deadline - clock()))
        except Exception as error:
            pause = 2.0**attempt
            out_of_time = attempt == _ATTEMPTS - 1 or clock() + pause >= deadline
            if out_of_time or not is_transient(error):
                raise
            sleep(pause)
    raise AssertionError("unreachable")


def is_transient_status(status: int) -> bool:
    return status in (408, 409, 429) or status >= 500
