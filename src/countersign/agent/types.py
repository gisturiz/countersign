"""Provider-neutral types shared by the loop, providers and tools."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from countersign.agent.budgets import Usage
from countersign.domain.models import AccountId, CustomerId


class Ticket(BaseModel):
    """Everything except `body` comes from the ticket system and is trusted."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    requester: CustomerId | AccountId
    channel: Literal["email", "chat", "internal"]
    body: str = Field(max_length=20_000)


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


@dataclass(frozen=True, slots=True)
class ToolResult:
    status: Literal["ok", "malformed", "failed"]
    """`malformed`: the model's call was invalid. `failed`: the call was valid but did not work."""
    content: str


@dataclass(frozen=True, slots=True)
class UserMessage:
    text: str


@dataclass(frozen=True, slots=True)
class AssistantMessage:
    text: str
    tool_calls: tuple[ToolCall, ...]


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


class ModelProvider(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse:
        """Make one model call. Must give up once `timeout_seconds` has passed."""
        ...


class ToolExecutor(Protocol):
    """What the loop can do to the outside world. From M3 the only implementation is the gateway."""

    @property
    def specs(self) -> Sequence[ToolSpec]: ...

    def execute(self, ticket: Ticket, call: ToolCall) -> ToolResult: ...


class Outcome(StrEnum):
    RESOLVED = "resolved"
    NEEDS_CLARIFICATION = "needs_clarification"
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
