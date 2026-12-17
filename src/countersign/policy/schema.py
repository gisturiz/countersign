"""The policy file: its schema, and a loader that refuses anything invalid or incomplete."""

import hashlib
import json
from collections.abc import Hashable
from pathlib import Path
from typing import Annotated, Any, Literal, Self, get_args

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from countersign.domain.money import Money

type Invariant = Literal[
    "customer_owns_object",
    "no_write_if_customer_flagged",
    "no_refund_on_disputed_charge",
    "refund_within_remaining",
    "no_repeat_in_ticket",
    "no_write_while_unresolved",
]
INVARIANTS = frozenset[str](get_args(Invariant.__value__))

# A rule can only restrict, so "allow" isn't a valid outcome.
type Restriction = Literal["deny", "require_approval"]


class PolicyError(Exception):
    """The policy can't be used. Startup must stop."""


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


class _Rule(_Strict):
    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    outcome: Restriction


class AmountThreshold(_Rule):
    type: Literal["amount_threshold"]
    action: Literal["create_refund"]
    auto_approve_max: dict[str, int]
    """Currency to minor units. A currency that isn't listed is never automatic."""

    @model_validator(mode="after")
    def _amounts_are_money(self) -> Self:
        for currency, amount in self.auto_approve_max.items():
            Money(amount=amount, currency=currency)
        return self


class DuplicateRefund(_Rule):
    type: Literal["duplicate_refund"]
    window_hours: int = Field(ge=1)


class InjectionFlagged(_Rule):
    type: Literal["injection_flagged"]


class TicketCap(_Rule):
    type: Literal["action_cap"]
    scope: Literal["ticket"]
    max_writes: int = Field(ge=0)


class CustomerCap(_Rule):
    type: Literal["action_cap"]
    scope: Literal["customer"]
    window_minutes: int = Field(ge=1)
    max_writes: int = Field(ge=0)


type ActionCap = Annotated[TicketCap | CustomerCap, Field(discriminator="scope")]
type Rule = Annotated[
    AmountThreshold | DuplicateRefund | InjectionFlagged | ActionCap, Field(discriminator="type")
]
_REQUIRED_RULES = (AmountThreshold, DuplicateRefund, InjectionFlagged, TicketCap, CustomerCap)


class Approvals(_Strict):
    expiry_minutes: int = Field(ge=1, le=1440)


class Policy(_Strict):
    version: Literal[1]
    invariants: tuple[Invariant, ...]
    rules: tuple[Rule, ...]
    approvals: Approvals

    @model_validator(mode="after")
    def _is_complete(self) -> Self:
        missing = INVARIANTS - set(self.invariants)
        if missing:
            raise ValueError(f"missing invariants: {', '.join(sorted(missing))}")
        present = {type(rule) for rule in self.rules}
        absent = [kind.__name__ for kind in _REQUIRED_RULES if kind not in present]
        if absent:
            raise ValueError(f"missing rules: {', '.join(absent)}")
        ids = [rule.id for rule in self.rules]
        if len(set(ids)) != len(ids):
            raise ValueError("rule ids must be unique")
        return self

    @property
    def digest(self) -> str:
        """Identifies the rules in force. Comments and formatting don't change it."""
        return hashlib.sha256(
            json.dumps(self.model_dump(mode="json"), sort_keys=True).encode()
        ).hexdigest()


class _Loader(yaml.SafeLoader):
    """Safe YAML that rejects duplicate keys, which PyYAML would silently resolve to the last."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        keys = [self.construct_object(key, deep=True) for key, _ in node.value]  # pyright: ignore[reportUnknownMemberType]
        if len(set(keys)) != len(keys):
            raise yaml.YAMLError("duplicate key")
        return super().construct_mapping(node, deep)


def parse_policy(text: str) -> Policy:
    try:
        # Through JSON, so that strict validation sees arrays and not Python lists.
        data = json.dumps(yaml.load(text, _Loader))  # noqa: S506 - _Loader is a SafeLoader
        return Policy.model_validate_json(data)
    except ValidationError as error:
        problems = [
            f"{'.'.join(map(str, e['loc'])) or 'policy'}: {e['msg']}" for e in error.errors()
        ]
        raise PolicyError("; ".join(problems)) from None
    except (yaml.YAMLError, TypeError, ValueError, RecursionError) as error:
        raise PolicyError(f"not valid policy YAML ({type(error).__name__})") from None


def load_policy(path: Path) -> Policy:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise PolicyError(f"cannot read {path} ({type(error).__name__})") from None
    return parse_policy(text)
