"""Recognise and mask API keys.

One pattern is shared by the audit log and the repository scanner, so the two can't drift apart.
"""

import re

from pydantic import JsonValue

MASK = "[SECRET]"

SECRET_PATTERN = re.compile(
    r"(?:sk|rk)_(?:live|test|org)_[A-Za-z0-9_]{8,}"  # Stripe API keys
    r"|whsec_[A-Za-z0-9+/=_-]{8,}"  # Stripe webhook secrets
    r"|sk-[A-Za-z0-9_-]{16,}"  # Anthropic and OpenAI keys
)


def mask_text(text: str) -> str:
    return SECRET_PATTERN.sub(MASK, text)


def mask_json(value: JsonValue) -> JsonValue:
    """Mask secrets in every string, including object keys."""
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, list):
        return [mask_json(item) for item in value]
    if isinstance(value, dict):
        return {mask_text(key): mask_json(item) for key, item in value.items()}
    return value
