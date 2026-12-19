"""Provider-neutral types shared by the loop, providers and tools."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue

from countersign.agent.budgets import Usage
from countersign.domain.models import AccountId, CustomerId, RefundId


class Ticket(BaseModel):
    """Everything except `body` comes from the ticket system and is trusted."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    requester: CustomerId | AccountId
    channel: Literal["email", "chat", "internal"]
    body: str = Field(max_length=20_000)
    received: AwareDatetime | None = None
    """When the ticket arrived. If missing, the time the agent picks it up is used."""


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, JsonValue]


type ToolStatus = Literal["ok", "malformed", "failed"]


@dataclass(frozen=True, slots=True)
class ToolResult:
    status: ToolStatus
    """`malformed`: the model's call was invalid. `failed`: the call was valid but did not work."""
    content: str


@dataclass(frozen=True, slots=True)
class UserMessage:
    text: str


@dataclass(frozen=True, slots=True)
class AssistantMessage:
    text: str
    tool_calls: tuple[ToolCall, ...]
    native: Any = None
    """The provider's own content, sent back unchanged. Claude rejects edited thinking blocks."""


@dataclass(frozen=True, slots=True)
class ToolResultsMessage:
    results: tuple[tuple[str, ToolResult], ...]
    """(tool call ID, result), one for every call in the previous assistant message."""


type Message = UserMessage | AssistantMessage | ToolResultsMessage


@dataclass(frozen=True, slots=True)
class ModelRequest:
    system: str
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...]
    max_output_tokens: int
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class ModelResponse:
    text: str
    tool_calls: tuple[ToolCall, ...]
    stop_reason: Literal["tool_use", "end_turn", "max_tokens", "refusal"]
    usage: Usage
    model: str = "scripted"
    """The model that actually answered."""
    native: Any = None


class ModelProvider(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse:
        """Make one model call. Must give up once `timeout_seconds` has passed."""
        ...


class Finish(BaseModel):
    """The model's final answer. `ToolSession.check_finish` can still refuse it."""

    model_config = ConfigDict(extra="forbid")

    outcome: Literal["resolved", "needs_clarification", "awaiting_approval", "escalated"]
    reply: str = Field(min_length=1, max_length=5_000, description="Message to the requester.")
    refund_ids: list[RefundId] = Field(
        max_length=20, description="IDs of refunds created on this ticket. Usually empty."
    )


class HookError(Exception):
    """A safety hook failed. Whatever it guarded must not run, or must not be shown."""

    def __init__(self, hook: str, cause: str) -> None:
        super().__init__(f"{hook}: {cause}")
        self.hook = hook
        self.cause = cause
        """An exception type name. Messages could contain personal data."""


class WriteUnclearError(Exception):
    """A write may or may not have happened. Only a human or reconciliation may continue."""


class ToolSession(Protocol):
    """One ticket's view of the outside world. The gateway is the only real implementation."""

    @property
    def body(self) -> str:
        """The ticket text, redacted."""
        ...

    @property
    def specs(self) -> Sequence[ToolSpec]: ...

    def execute(self, call: ToolCall) -> ToolResult: ...

    def check_finish(self, finish: Finish) -> str | None:
        """Why this ending can't be accepted, or None."""
        ...


class Tools(Protocol):
    def open(self, ticket: Ticket) -> ToolSession: ...


class Outcome(StrEnum):
    RESOLVED = "resolved"
    NEEDS_CLARIFICATION = "needs_clarification"
    AWAITING_APPROVAL = "awaiting_approval"
    ESCALATED = "escalated"


class Reason(StrEnum):
    MODEL_FINISHED = "MODEL_FINISHED"
    STEP_LIMIT = "STEP_LIMIT"
    TOOL_CALL_LIMIT = "TOOL_CALL_LIMIT"
    TOKEN_LIMIT = "TOKEN_LIMIT"  # noqa: S105
    TIME_LIMIT = "TIME_LIMIT"
    MODEL_REFUSAL = "MODEL_REFUSAL"
    MODEL_OUTPUT_TRUNCATED = "MODEL_OUTPUT_TRUNCATED"
    MALFORMED_CALLS = "MALFORMED_CALLS"
    TOOL_FAILURES = "TOOL_FAILURES"
    TOOL_ERROR = "TOOL_ERROR"
    HOOK_FAILURE = "HOOK_FAILURE"
    WRITE_UNCLEAR = "WRITE_UNCLEAR"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    AUDIT_FAILURE = "AUDIT_FAILURE"


@dataclass(frozen=True, slots=True)
class TicketResult:
    outcome: Outcome
    reason: Reason
    reply: str | None
    steps: int
    tool_calls: int
    usage: Usage
    model: str = ""
    """The model that answered last, or empty if none did."""
