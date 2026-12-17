"""Shared test helpers. Key-shaped strings are assembled so the secret scan stays meaningful."""

from collections.abc import Callable, Sequence

from pydantic import JsonValue

from countersign.agent.budgets import Usage
from countersign.agent.types import Finish, ModelResponse, Ticket, ToolCall, ToolResult, ToolSpec

BODY = "x4Kq" * 6
TEST_RESTRICTED = "rk_" + "test_" + BODY
TEST_SECRET = "sk_" + "test_" + BODY
LIVE_SECRET = "sk_" + "live_" + BODY
LIVE_RESTRICTED = "rk_" + "live_" + BODY

LOOKUP = ToolSpec("lookup", "Look something up.", {"type": "object"})


def ticket(body: str = "Where is my refund?") -> Ticket:
    return Ticket(id="T-1", requester="cus_a", channel="email", body=body)


def calls(*tool_calls: ToolCall, tokens: int = 100) -> ModelResponse:
    return ModelResponse("", tool_calls, "tool_use", Usage(uncached_input=tokens))


def lookup(call_id: str = "c1") -> ToolCall:
    return ToolCall(call_id, "lookup", {"id": "ch_1"})


def finish(
    outcome: str = "resolved",
    call_id: str = "end",
    reply: str = "Done.",
    refunds: Sequence[str] = (),
) -> ToolCall:
    arguments: dict[str, JsonValue] = {"outcome": outcome, "reply": reply, "refund_ids": [*refunds]}
    return ToolCall(call_id, "finish_ticket", arguments)


class FakeTools:
    """A gateway and its session in one, with no Stripe behind it."""

    def __init__(
        self, behaviour: Callable[[ToolCall], ToolResult] = lambda _: ToolResult("ok", "{}")
    ) -> None:
        self._behaviour = behaviour
        self.executed: list[ToolCall] = []

    def open(self, ticket: Ticket) -> "FakeTools":
        self.body = ticket.body
        return self

    def check_finish(self, finish: Finish) -> str | None:
        return None

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return [LOOKUP]

    def execute(self, call: ToolCall) -> ToolResult:
        self.executed.append(call)
        return self._behaviour(call)
