"""Shared test helpers. Key-shaped strings are assembled so the secret scan stays meaningful."""

from collections.abc import Callable, Sequence

from countersign.agent.budgets import Usage
from countersign.agent.types import ModelResponse, Ticket, ToolCall, ToolResult, ToolSpec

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


def finish(outcome: str = "resolved", call_id: str = "end") -> ToolCall:
    return ToolCall(call_id, "finish_ticket", {"outcome": outcome, "reply": "Done."})


class FakeTools:
    def __init__(
        self, behaviour: Callable[[ToolCall], ToolResult] = lambda _: ToolResult("ok", "{}")
    ) -> None:
        self._behaviour = behaviour
        self.executed: list[ToolCall] = []

    @property
    def specs(self) -> Sequence[ToolSpec]:
        return [LOOKUP]

    def execute(self, ticket: Ticket, call: ToolCall) -> ToolResult:
        self.executed.append(call)
        return self._behaviour(call)
