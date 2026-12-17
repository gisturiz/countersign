"""Estimates what model calls cost, from a dated price list."""

import re
from decimal import Decimal
from functools import cache
from importlib.resources import files

import yaml
from pydantic import BaseModel, ConfigDict

from countersign.agent.budgets import Usage

_PER = Decimal(1_000_000)


class Price(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    input: Decimal
    cache_write: Decimal
    cache_read: Decimal
    output: Decimal


@cache
def _prices() -> dict[str, Price]:
    raw = yaml.safe_load(files("countersign").joinpath("prices.yaml").read_text("utf-8"))
    return {name: Price.model_validate(price) for name, price in raw["models"].items()}


def is_priced(model: str) -> bool:
    return cost_usd(model, Usage()) is not None


def cost_usd(model: str, usage: Usage) -> Decimal | None:
    """None if the model has no listed price."""
    price = _prices().get(re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model))  # ignore a version date
    if price is None:
        return None
    return (
        usage.uncached_input * price.input
        + usage.cache_write * price.cache_write
        + usage.cache_read * price.cache_read
        + usage.output * price.output
    ) / _PER
