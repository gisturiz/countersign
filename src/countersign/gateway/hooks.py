"""What runs around every tool call: bounded execution, inspection and output rendering."""

import json
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import JsonValue

from countersign.agent.prompts import untrusted
from countersign.agent.types import HookError
from countersign.gateway.injection import scan
from countersign.gateway.redaction import Redactor, has_leak

MAX_RESULT_CHARS = 20_000
MAX_TEXT_CHARS = 1_000

# Stripe advises telling the customer only that the card was declined. If the model never sees the
# real reason, it can't disclose it. https://docs.stripe.com/declines/codes
SENSITIVE_DECLINES = frozenset(
    "fraudulent lost_card merchant_blacklist pickup_card stolen_card".split()
)
_DECLINE_FIELDS = frozenset({"decline_code", "failure_code"})
_FREE_TEXT = frozenset({"description", "name", "statement_descriptor"})
_FREE_TEXT_TREES = frozenset({"metadata", "evidence"})


@dataclass(frozen=True, slots=True)
class Untrusted:
    """Text written by someone outside the team. Only `Inspector.render` can turn it into output."""

    source: str
    text: str


type Node = str | int | float | bool | Untrusted | Sequence["Node"] | Mapping[str, "Node"] | None
type View = dict[str, Node]


def run_hook[T](name: str, seconds: float, work: Callable[[], T]) -> T:
    """Run a hook with a deadline. Any failure becomes a HookError, which callers must deny on.

    An abandoned hook may keep running, so hooks must have no outside effects. The deadline can't
    interrupt a single long regex match, so patterns are kept linear and input is size-limited.
    """
    results: list[T] = []
    errors: list[Exception] = []

    def target() -> None:
        try:
            results.append(work())
        except Exception as error:  # noqa: BLE001 - reported to the caller below
            errors.append(error)

    thread = threading.Thread(target=target, name=f"hook-{name}", daemon=True)
    thread.start()
    thread.join(seconds)
    if errors:
        raise HookError(name, type(errors[0]).__name__) from errors[0]
    if not results:
        raise HookError(name, "Timeout")
    return results[0]


class Inspector:
    """Everything one ticket's hooks remember: placeholders, and whether the ticket is tainted."""

    def __init__(self) -> None:
        self.tainted = False
        self._redactor = Redactor()
        self._raw: list[Any] = []
        self._new_flags: list[tuple[str, frozenset[str]]] = []
        self._seen_flags: set[tuple[str, frozenset[str]]] = set()

    def saw(self, raw: Any) -> None:  # noqa: ANN401 - raw Stripe JSON
        """Queue a raw Stripe response. It is inspected inside the next hook, not here."""
        self._raw.append(raw)

    def inspect_raw(self) -> None:
        """Learn personal values, and flag injection in fields the model is never shown."""
        pending = list(self._raw)
        for raw in pending:
            self._redactor.learn(raw)
            for text in _free_text(raw):
                self._flag("stripe_free_text", text)
        del self._raw[: len(pending)]  # only now, so a failed inspection is repeated

    def clean(self, source: str, text: str) -> str:
        self._flag(source, text)
        return self._redactor.redact(text)

    def restore(self, text: str) -> str:
        return self._redactor.restore(text)

    def render(self, view: View) -> str:
        """The only way a tool result becomes text for the model."""
        self.inspect_raw()
        content = json.dumps(self._render("", view), separators=(",", ":"), allow_nan=False)
        if len(content) > MAX_RESULT_CHARS:
            raise ValueError("result too large")
        if has_leak(content):
            raise ValueError("result still contains personal data or a secret")
        return content

    def take_flags(self) -> list[tuple[str, frozenset[str]]]:
        """Flags not yet written to the audit log."""
        flags, self._new_flags = self._new_flags, []
        return flags

    def _flag(self, source: str, text: str) -> None:
        patterns = scan(text)
        if patterns:
            self.tainted = True
            flag = (source, patterns)
            if flag not in self._seen_flags:
                self._seen_flags.add(flag)
                self._new_flags.append(flag)

    def _render(self, key: str, node: Node) -> JsonValue:
        match node:
            case Untrusted(source, text):
                cleaned = self.clean(source, text)
                if len(cleaned) > MAX_TEXT_CHARS:  # cut after redaction, so nothing is half hidden
                    cleaned = cleaned[:MAX_TEXT_CHARS] + " [truncated]"
                return untrusted(source, cleaned)
            case str() if key in _DECLINE_FIELDS and node in SENSITIVE_DECLINES:
                return "generic_decline"
            case str() | int() | float() | None:
                return node
            case Mapping():
                return {name: self._render(name, value) for name, value in node.items()}
            case _:
                return [self._render(key, value) for value in node]


def _free_text(raw: Any, inside: bool = False) -> Iterator[str]:  # noqa: ANN401
    if isinstance(raw, str):
        if inside:
            yield raw
    elif isinstance(raw, dict):
        for key, value in raw.items():  # pyright: ignore[reportUnknownVariableType]
            name = str(key)  # pyright: ignore[reportUnknownArgumentType]
            if inside:
                yield name
            tree = inside or name in _FREE_TEXT_TREES
            yield from _free_text(value, tree or (name in _FREE_TEXT and isinstance(value, str)))
    elif isinstance(raw, list):
        for value in raw:  # pyright: ignore[reportUnknownVariableType]
            yield from _free_text(value, inside)
