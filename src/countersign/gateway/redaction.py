"""Replaces personal data and secrets with stable placeholders such as [EMAIL_1].

The policy, including what this misses, is in docs/REDACTION.md.
"""

import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from countersign.gateway.injection import normalise
from countersign.secrets import SECRET_PATTERN, mask_text

EMAIL = re.compile(r"[^\s@<>\"'(),:;\[\]]{1,64}@[^\W_][\w-]{0,62}(?:\.[\w-]{1,63}){1,8}")
CARD = re.compile(r"(?<![\w.])\d(?:[ -]?\d){12,18}(?!\w)")
_LAST4 = re.compile(
    r"(?i)(\b(?:ending(?: in| with)?|last (?:4|four)(?: digits)?(?: are| is| of)?)"
    r"|[x*\u2022.]{2,})([ :#-]{0,3})(\d{4})\b"
)
_GOVERNMENT_ID = re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])")
_PHONE = re.compile(r"(?<![\w.-])\+?\(?\d[\d ().-]{7,18}\d(?!\w)")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_STREET = re.compile(
    r"\b\d{1,6}[A-Za-z]? (?:[A-Z0-9][\w'.-]{0,30} ){1,4}"
    r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Place|Pl|Way|"
    r"Square|Sq|Terrace|Close|Crescent|Highway|Hwy)\b\.?"
    r"(?:,? (?:Apt|Apartment|Unit|Suite|Flat|#) ?\w{1,6})?"
)
_POSTCODE = re.compile(
    r"\b[A-Z]{2} \d{5}(?:-\d{4})?\b|\b[A-Z]{1,2}\d[A-Z\d]? ?\d[A-Z]{2}\b"  # US state + ZIP, UK
)
_WORD = r"[A-Z][a-z\u00df-\u00ff'-]{1,30}"
_NAME = re.compile(
    r"\b((?i:my name is|my name's|i am|i'm|this is|dear|regards|sincerely|thanks|thank you|cheers"
    r"|mr|mrs|ms|miss|dr|signed)[.,]?\s{1,3})"
    rf"({_WORD}(?: {_WORD}){{0,2}})"
)
_PLACEHOLDER = re.compile(r"\[([A-Z]+_\d+|SECRET)\]")

# Stripe fields whose values are personal, so they can also be removed from free text.
_KNOWN = {
    "name": "NAME",
    "email": "EMAIL",
    "receipt_email": "EMAIL",
    "phone": "PHONE",
    "line1": "ADDRESS",
    "line2": "ADDRESS",
    "city": "ADDRESS",
    "postal_code": "ADDRESS",
    "last4": "LAST4",
}


class Redactor:
    """Holds one ticket's placeholders. The same value always gets the same one."""

    def __init__(self) -> None:
        self._labels: dict[tuple[str, str], str] = {}
        self._originals: dict[str, str] = {}
        self._counts: dict[str, int] = {}
        self._known: dict[str, str] = {}

    def learn(self, raw: Any) -> None:  # noqa: ANN401 - raw Stripe JSON
        """Remember the personal values in a Stripe response, at any depth."""
        for key, value in _strings(raw):
            kind = _KNOWN.get(key)
            value = normalise(value).strip()
            if kind is None or len(value) < 3:
                continue
            self._known[value] = kind
            if kind == "NAME":  # people rarely sign with their full name
                self._known.update({part: kind for part in value.split() if len(part) > 2})

    def redact(self, text: str) -> str:
        # Neutralise anything in the text that imitates a placeholder.
        text = _PLACEHOLDER.sub(r"(\1)", normalise(text))
        text = mask_text(text)
        text = EMAIL.sub(self._whole("EMAIL"), text)
        for value in sorted(self._known, key=len, reverse=True):
            pattern = re.compile(rf"(?<!\w){re.escape(value)}(?!\w)", re.IGNORECASE)
            text = pattern.sub(self._whole(self._known[value]), text)
        text = CARD.sub(self._whole("CARD"), text)
        text = _LAST4.sub(lambda m: m[1] + m[2] + self._label("LAST4", m[3]), text)
        text = _GOVERNMENT_ID.sub(self._whole("GOVID"), text)
        text = _PHONE.sub(self._phone, text)
        text = _STREET.sub(self._whole("ADDRESS"), text)
        text = _POSTCODE.sub(self._whole("ADDRESS"), text)
        return _NAME.sub(lambda m: m[1] + self._label("NAME", m[2]), text)

    def restore(self, text: str) -> str:
        """Put real values back, for a local file that only a human reads. Keys stay masked."""
        return _PLACEHOLDER.sub(lambda m: self._originals.get(m[0], m[0]), text)

    def _phone(self, match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match[0])
        if not 10 <= len(digits) <= 15 or _DATE.match(match[0]):
            return match[0]
        return self._label("PHONE", digits)

    def _whole(self, kind: str) -> Callable[[re.Match[str]], str]:
        return lambda match: self._label(kind, match[0])

    def _label(self, kind: str, value: str) -> str:
        key = (kind, value.casefold())
        if key not in self._labels:
            self._counts[kind] = self._counts.get(kind, 0) + 1
            self._labels[key] = f"[{kind}_{self._counts[kind]}]"
            self._originals[self._labels[key]] = value
        return self._labels[key]


def has_leak(text: str) -> bool:
    """A last check on finished output, independent of how it was built."""
    return any(pattern.search(text) for pattern in (SECRET_PATTERN, EMAIL, CARD))


def _strings(raw: Any, key: str = "") -> Iterator[tuple[str, str]]:  # noqa: ANN401
    """Every string in raw JSON, with the key it was found under."""
    if isinstance(raw, str):
        yield key, raw
    elif isinstance(raw, Mapping):
        for name, value in raw.items():  # pyright: ignore[reportUnknownVariableType]
            yield from _strings(value, str(name))  # pyright: ignore[reportUnknownArgumentType]
    elif isinstance(raw, list):
        for value in raw:  # pyright: ignore[reportUnknownVariableType]
            yield from _strings(value, key)
