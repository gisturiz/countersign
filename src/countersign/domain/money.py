"""Money as integer minor units. A wrong exponent is a 100x refund error, so nothing is guessed.

Source: https://docs.stripe.com/currencies (read 2026-12-17). Currencies not listed are rejected.
"""

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

ZERO_DECIMAL = frozenset(
    """
    bif clp djf gnf jpy kmf krw mga pyg rwf vnd vuv xaf xof xpf
    """.split()
)

TWO_DECIMAL = frozenset(
    """
    aed afn all amd ang aoa ars aud awg azn bam bbd bdt bmd bnd bob brl bsd bwp byn bzd cad
    cdf chf cny cop crc cve czk dkk dop dzd egp etb eur fjd fkp gbp gel gip gmd gtq gyd hkd
    hnl htg huf idr ils inr isk jmd kes kgs khr kyd kzt lak lbp lkr lrd lsl mad mdl mkd mmk
    mnt mop mur mvr mwk mxn myr mzn nad ngn nio nok npr nzd pab pen pgk php pkr pln qar ron
    rsd rub sar sbd scr sek sgd shp sle sos srd std szl thb tjs top try ttd twd tzs uah ugx
    usd uyu uzs wst xcd xcg yer zar zmw
    """.split()
)

# Stripe sends these as two-decimal amounts whose decimals are always 00. Stripe's page lists UGX
# as zero-decimal too, but its special-case rule says 5 UGX is sent as 500. We follow that rule.
WHOLE_UNITS_ONLY = frozenset({"isk", "ugx"})


class CurrencyMismatchError(ValueError):
    """Amounts in different currencies were combined. Countersign never converts currency."""


class Money(BaseModel):
    """A non-negative amount in Stripe's minor units."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    amount: int = Field(ge=0)
    currency: str

    @model_validator(mode="after")
    def _check_currency(self) -> Self:
        if self.currency not in ZERO_DECIMAL | TWO_DECIMAL:
            raise ValueError("unsupported currency; expected a lowercase code Stripe lists")
        if self.currency in WHOLE_UNITS_ONLY and self.amount % 100:
            raise ValueError(f"{self.currency} amounts must be a multiple of 100")
        return self

    def __add__(self, other: "Money") -> "Money":
        self._require_same_currency(other)
        return Money(amount=self.amount + other.amount, currency=self.currency)

    def __sub__(self, other: "Money") -> "Money":
        """Subtract. Raises if the result would be negative."""
        self._require_same_currency(other)
        return Money(amount=self.amount - other.amount, currency=self.currency)

    def exceeds(self, other: "Money") -> bool:
        self._require_same_currency(other)
        return self.amount > other.amount

    def __str__(self) -> str:
        code = self.currency.upper()
        if self.currency in ZERO_DECIMAL:
            return f"{self.amount:,} {code}"
        major, minor = divmod(self.amount, 100)
        return f"{major:,}.{minor:02d} {code}"

    def _require_same_currency(self, other: "Money") -> None:
        if self.currency != other.currency:
            raise CurrencyMismatchError(f"cannot combine {self.currency} and {other.currency}")
