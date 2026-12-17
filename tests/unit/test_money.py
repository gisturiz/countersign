import pytest
from pydantic import ValidationError

from countersign.domain.money import CurrencyMismatchError, Money


@pytest.mark.parametrize(
    ("amount", "currency", "text"),
    [
        (1099, "usd", "10.99 USD"),
        (5, "usd", "0.05 USD"),
        (20000, "jpy", "20,000 JPY"),
        (500, "isk", "5.00 ISK"),
        (500, "ugx", "5.00 UGX"),
        (1045, "huf", "10.45 HUF"),
        (80045, "twd", "800.45 TWD"),
        (123456789, "eur", "1,234,567.89 EUR"),
    ],
)
def test_display_uses_the_right_exponent(amount: int, currency: str, text: str) -> None:
    assert str(Money(amount=amount, currency=currency)) == text


@pytest.mark.parametrize("currency", ["isk", "ugx"])
def test_whole_unit_currencies_reject_fractions(currency: str) -> None:
    with pytest.raises(ValidationError, match="multiple of 100"):
        Money(amount=501, currency=currency)


@pytest.mark.parametrize("currency", ["USD", "kwd", "xxx", "", "usd "])
def test_unknown_currencies_are_rejected(currency: str) -> None:
    with pytest.raises(ValidationError, match="unsupported currency"):
        Money(amount=100, currency=currency)


@pytest.mark.parametrize("amount", [10.0, 10.5, "10", True, -1, None])
def test_only_non_negative_integers(amount: object) -> None:
    with pytest.raises(ValidationError):
        Money.model_validate({"amount": amount, "currency": "usd"})


def test_currencies_never_mix() -> None:
    usd, eur = Money(amount=1, currency="usd"), Money(amount=1, currency="eur")
    for operation in (usd.__add__, usd.__sub__, usd.exceeds):
        with pytest.raises(CurrencyMismatchError):
            operation(eur)


def test_subtraction_cannot_go_negative() -> None:
    with pytest.raises(ValidationError):
        _ = Money(amount=1, currency="usd") - Money(amount=2, currency="usd")
