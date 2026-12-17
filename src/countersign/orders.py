"""Synthetic order records: the shipping and message history a merchant's own system would hold."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter

from countersign.domain.models import ChargeId


class OrderMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    at: AwareDatetime
    sender: Annotated[str, Field(pattern="^(customer|merchant)$")]
    text: str
    """Untrusted, and may contain personal data."""


class Order(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    order_id: str = Field(pattern=r"^[A-Za-z0-9-]{1,64}$")
    shipped_at: AwareDatetime | None = None
    delivered_at: AwareDatetime | None = None
    carrier: str | None = Field(default=None, pattern=r"^[A-Za-z0-9 &.-]{1,60}$")
    tracking_number: str | None = None
    messages: tuple[OrderMessage, ...] = ()


class OrderStore:
    _adapter = TypeAdapter(dict[ChargeId, Order])

    def __init__(self, orders: Mapping[str, Order]) -> None:
        self._orders = dict(orders)

    @classmethod
    def load(cls, path: Path) -> "OrderStore":
        return cls(cls._adapter.validate_json(path.read_bytes()))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = self._adapter.dump_python(self._orders, mode="json")
        path.write_text(json.dumps(data, indent=2) + "\n")

    def get(self, charge_id: str) -> Order | None:
        return self._orders.get(charge_id)
