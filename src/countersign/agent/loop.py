"""The agent loop: ask the model, run its tool calls, repeat until finished or out of budget.

Every exit other than a valid `finish_ticket` call is an escalation to a human.
"""

import hashlib
import json
import time
from collections.abc import Callable
from typing import Literal, NoReturn

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from countersign.agent.budgets import Limits, Usage
from countersign.agent.prompts import SYSTEM_PROMPT, render_ticket
from countersign.agent.types import (
    AssistantMessage,
    Message,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    Outcome,
    Reason,
    Ticket,
    TicketResult,
    ToolCall,
    ToolExecutor,
    ToolResult,
    ToolResultsMessage,
    ToolSpec,
    UserMessage,
)
from countersign.audit.log import AuditError, AuditKind, AuditLog

FINISH = "finish_ticket"


class _Finish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Literal["resolved", "needs_clarification", "escalated"]
    reply: str = Field(min_length=1, max_length=5_000)


FINISH_SPEC = ToolSpec(
    name=FINISH,
    description="End the ticket with an outcome and a reply. Must be the only call in its turn.",
    input_schema=_Finish.model_json_schema(),
)


class _Escalate(Exception):
    def __init__(self, reason: Reason) -> None:
        super().__init__(reason)
        self.reason = reason


class AgentLoop:
    def __init__(
        self,
        provider: ModelProvider,
        tools: ToolExecutor,
        audit: AuditLog,
        limits: Limits | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._provider = provider
        self._tools = tools
        self._audit = audit
        self._limits = limits or Limits()
        self._clock = clock

    def run(self, ticket: Ticket) -> TicketResult:
        return _Run(
            ticket, self._provider, self._tools, self._audit, self._limits, self._clock
        ).run()


class _Run:
    """State for a single ticket."""

    def __init__(
        self,
        ticket: Ticket,
        provider: ModelProvider,
        tools: ToolExecutor,
        audit: AuditLog,
        limits: Limits,
        clock: Callable[[], float],
    ) -> None:
        self._ticket = ticket
        self._provider = provider
        self._tools = tools
        self._audit = audit
        self._limits = limits
        self._clock = clock
        self._deadline = clock() + limits.max_seconds
        self._specs = (*tools.specs, FINISH_SPEC)
        self._tool_names = frozenset(spec.name for spec in tools.specs)
        # Append-only: current Claude models can reject a conversation whose history was edited.
        self._messages: list[Message] = [UserMessage(render_ticket(ticket))]
        self._usage = Usage()
        self._steps = 0
        self._tool_calls = 0
        self._malformed_streak = 0
        self._failure_streak = 0

    def run(self) -> TicketResult:
        try:
            self._record("ticket_started", {"channel": self._ticket.channel})
            finish = self._work()
            result = self._result(Outcome(finish.outcome), Reason.MODEL_FINISHED, finish.reply)
        except _Escalate as stop:
            result = self._result(Outcome.ESCALATED, stop.reason, None)
        except AuditError:
            return self._result(Outcome.ESCALATED, Reason.AUDIT_FAILURE, None)
        try:
            self._record(
                "ticket_finished",
                {
                    "outcome": result.outcome.value,
                    "reason": result.reason.value,
                    "steps": result.steps,
                    "tool_calls": result.tool_calls,
                    "budgeted_tokens": result.usage.budgeted,
                },
            )
        except AuditError:
            return self._result(Outcome.ESCALATED, Reason.AUDIT_FAILURE, None)
        return result

    def _work(self) -> _Finish:
        while True:
            response = self._ask_model()
            finish = self._handle(response)
            if finish is not None:
                return finish

    def _ask_model(self) -> ModelResponse:
        if self._steps >= self._limits.max_steps:
            self._escalate(Reason.STEP_LIMIT)
        tokens_left = self._limits.max_tokens - self._usage.budgeted
        if tokens_left <= 0:
            self._escalate(Reason.TOKEN_LIMIT)
        request = ModelRequest(
            system=SYSTEM_PROMPT,
            messages=tuple(self._messages),
            tools=self._specs,
            max_output_tokens=min(self._limits.max_output_tokens, tokens_left),
            timeout_seconds=self._seconds_left(),
        )
        self._steps += 1
        try:
            response = self._provider.complete(request)
        except Exception as error:  # noqa: BLE001 - any provider failure must escalate
            # The message may quote the request, so only the type is recorded.
            self._record("model_response", {"error": type(error).__name__})
            self._escalate(Reason.PROVIDER_ERROR)
        self._usage += response.usage
        self._record(
            "model_response",
            {
                "stop_reason": response.stop_reason,
                "uncached_input": response.usage.uncached_input,
                "cache_write": response.usage.cache_write,
                "cache_read": response.usage.cache_read,
                "output": response.usage.output,
            },
        )
        if self._usage.budgeted > self._limits.max_tokens:
            self._escalate(Reason.TOKEN_LIMIT)
        self._seconds_left()
        return response

    def _handle(self, response: ModelResponse) -> _Finish | None:
        """Act on one response. Returns the final answer, or None to continue."""
        if response.stop_reason == "refusal":
            self._escalate(Reason.MODEL_REFUSAL)
        if response.stop_reason == "max_tokens":
            self._escalate(Reason.MODEL_OUTPUT_TRUNCATED)  # its tool calls may be incomplete
        calls = response.tool_calls
        ids = {call.id for call in calls}
        if len(ids) != len(calls) or (calls and response.stop_reason != "tool_use"):
            self._escalate(Reason.PROVIDER_ERROR)

        self._messages.append(AssistantMessage(response.text, calls))
        if not calls:
            self._note_malformed()
            self._messages.append(UserMessage(f"Call a tool, or call {FINISH} to end the ticket."))
            return None

        if any(call.name == FINISH for call in calls):
            finish = _parse_finish(calls)
            if finish is not None:
                return finish
            self._note_malformed()
            error = ToolResult(
                "malformed",
                f"Nothing was run. {FINISH} must be the only call and match its schema.",
            )
            self._messages.append(ToolResultsMessage(tuple((call.id, error) for call in calls)))
            return None

        results = tuple((call.id, self._execute(call)) for call in calls)
        if any(result.status == "malformed" for _, result in results):
            self._note_malformed()
        else:
            self._malformed_streak = 0
        self._messages.append(ToolResultsMessage(results))
        return None

    def _execute(self, call: ToolCall) -> ToolResult:
        self._seconds_left()
        if self._tool_calls >= self._limits.max_tool_calls:
            self._escalate(Reason.TOOL_CALL_LIMIT)
        self._tool_calls += 1
        known = call.name in self._tool_names
        # Recorded before the call runs: if this can't be written, nothing happens. Arguments are
        # logged only as a hash until redaction exists (M3).
        self._record(
            "tool_proposed",
            {
                "tool": call.name if known else "(unknown)",
                "arguments_sha256": _digest(call.arguments),
            },
        )
        if not known:
            result = ToolResult("malformed", "Unknown tool.")
        else:
            try:
                result = self._tools.execute(self._ticket, call)
            except Exception as error:  # noqa: BLE001 - outcome unknown, so stop rather than retry
                self._record("tool_result", {"error": type(error).__name__})
                self._escalate(Reason.TOOL_ERROR)
        self._record("tool_result", {"status": result.status})
        self._failure_streak = self._failure_streak + 1 if result.status == "failed" else 0
        if self._failure_streak >= self._limits.max_consecutive_tool_failures:
            self._escalate(Reason.TOOL_FAILURES)
        return result

    def _note_malformed(self) -> None:
        self._malformed_streak += 1
        if self._malformed_streak >= self._limits.max_consecutive_malformed:
            self._escalate(Reason.MALFORMED_CALLS)

    def _seconds_left(self) -> float:
        left = self._deadline - self._clock()
        if left <= 0:
            self._escalate(Reason.TIME_LIMIT)
        return left

    def _escalate(self, reason: Reason) -> NoReturn:
        raise _Escalate(reason)

    def _record(self, kind: AuditKind, payload: dict[str, JsonValue]) -> None:
        self._audit.append(kind, self._ticket.id, payload)

    def _result(self, outcome: Outcome, reason: Reason, reply: str | None) -> TicketResult:
        return TicketResult(outcome, reason, reply, self._steps, self._tool_calls, self._usage)


def _parse_finish(calls: tuple[ToolCall, ...]) -> _Finish | None:
    if len(calls) != 1:
        return None
    try:
        return _Finish.model_validate(calls[0].arguments)
    except ValidationError:
        return None


def _digest(arguments: dict[str, JsonValue]) -> str:
    return hashlib.sha256(json.dumps(arguments, sort_keys=True).encode()).hexdigest()
