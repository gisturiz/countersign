"""Configuration, read from the environment. Any problem stops startup."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from countersign.agent.budgets import Limits

SEED_KEY = "STRIPE_SEED_KEY"
DEFAULT_MODEL = "claude-opus-5-5"

_TEST_KEY = re.compile(r"(sk|rk)_test_[A-Za-z0-9_]{8,}")
_LIVE_KEY = re.compile(r"\s*(?:sk|rk)_live_")


class ConfigError(Exception):
    """Configuration is missing or unsafe. Messages never contain key material."""


@dataclass(frozen=True, slots=True)
class StripeTestKey:
    """A Stripe key proven to be test mode. Printing it never reveals the value."""

    _value: str = field(repr=False)
    variable: str = "STRIPE_API_KEY"
    """Where the key came from, for error messages."""

    def __post_init__(self) -> None:
        if not self._value:
            raise ConfigError(f"{self.variable} is not set. Use a Stripe test key.")
        if _LIVE_KEY.match(self._value):
            raise ConfigError(
                f"{self.variable} is a LIVE key. Countersign only runs in test mode. "
                "Remove the key from this environment and use a test key."
            )
        if not _TEST_KEY.fullmatch(self._value):
            raise ConfigError(
                f"{self.variable} is not a recognised Stripe test key. "
                "It must start with rk_test_ or sk_test_ and contain no spaces or quotes."
            )

    @property
    def kind(self) -> Literal["restricted", "unrestricted"]:
        return "restricted" if self._value.startswith("rk_") else "unrestricted"

    def reveal(self) -> str:
        """Return the raw key. Only the Stripe client may call this."""
        return self._value


@dataclass(frozen=True, slots=True)
class Settings:
    limits: Limits
    audit_log: Path
    ledger: Path
    policy: Path
    model: str


def load_stripe_key(env: Mapping[str, str]) -> StripeTestKey:
    return StripeTestKey(env.get("STRIPE_API_KEY", ""))


def load_settings(env: Mapping[str, str]) -> Settings:
    if SEED_KEY in env:
        raise ConfigError(
            f"{SEED_KEY} is set. The agent must not be able to read the seeding key, "
            "so keep it in .env.seed."
        )
    if env.get("STRIPE_API_KEY"):
        load_stripe_key(env)  # a live key is refused even when the fake Stripe would be used
    defaults = Limits()
    return Settings(
        limits=Limits(
            max_steps=_positive_int(env, "COUNTERSIGN_MAX_STEPS", defaults.max_steps),
            max_tool_calls=_positive_int(
                env, "COUNTERSIGN_MAX_TOOL_CALLS", defaults.max_tool_calls
            ),
            max_tokens=_positive_int(env, "COUNTERSIGN_MAX_TOKENS", defaults.max_tokens),
            max_seconds=_positive_int(env, "COUNTERSIGN_MAX_SECONDS", defaults.max_seconds),
        ),
        audit_log=Path(env.get("COUNTERSIGN_AUDIT_LOG") or "var/audit.jsonl"),
        ledger=Path(env.get("COUNTERSIGN_LEDGER") or "var/ledger.sqlite"),
        policy=Path(env.get("COUNTERSIGN_POLICY") or "policies/default.yaml"),
        model=env.get("COUNTERSIGN_MODEL") or DEFAULT_MODEL,
    )


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    if not re.fullmatch(r"[1-9][0-9]{0,8}", raw):
        raise ConfigError(f"{name} must be a whole number between 1 and 999999999.")
    return int(raw)
