"""Claude through the official SDK.

Refusals are returned to the loop, which escalates to a human. Server-side fallback to another model
is deliberately off: see docs/decisions/0009-anthropic-provider.md.
"""

import time
from collections.abc import Callable
from typing import Any, Literal, cast

import anthropic
from anthropic.types import (
    Message,
    MessageParam,
    TextBlockParam,
    ToolParam,
    ToolResultBlockParam,
)

from countersign.agent.budgets import Usage
from countersign.agent.types import (
    AssistantMessage,
    ModelRequest,
    ModelResponse,
    ToolCall,
    ToolResultsMessage,
    ToolSpec,
    UserMessage,
)
from countersign.agent.types import Message as LoopMessage

type Effort = Literal["low", "medium", "high", "xhigh", "max"]

_ATTEMPTS = 3
_STOP: dict[str, Literal["tool_use", "end_turn", "max_tokens", "refusal"]] = {
    "tool_use": "tool_use",
    "end_turn": "end_turn",
    "stop_sequence": "end_turn",
    "max_tokens": "max_tokens",
    "model_context_window_exceeded": "max_tokens",
    "refusal": "refusal",
}


class ProviderError(Exception):
    """The model's answer can't be used."""


class AnthropicProvider:
    def __init__(
        self,
        model: str,
        *,
        effort: Effort = "medium",
        client: anthropic.Anthropic | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._model = model
        self._effort: Effort = effort
        # The SDK's own retries could outlast the ticket's deadline, so they happen here instead.
        self._client = (client or anthropic.Anthropic()).with_options(max_retries=0)
        self._sleep = sleep
        self._clock = clock

    def complete(self, request: ModelRequest) -> ModelResponse:
        message = self._send(request)
        if message.model != self._model:
            raise ProviderError("a different model answered")
        stop = _STOP.get(message.stop_reason or "")
        if stop is None:
            raise ProviderError(f"unexpected stop reason {message.stop_reason}")
        usage = message.usage
        return ModelResponse(
            text="".join(b.text for b in message.content if b.type == "text"),
            tool_calls=tuple(
                ToolCall(b.id, b.name, cast("dict[str, Any]", b.input))
                for b in message.content
                if b.type == "tool_use"
            ),
            stop_reason=stop,
            usage=Usage(
                uncached_input=usage.input_tokens,
                cache_write=usage.cache_creation_input_tokens or 0,
                cache_read=usage.cache_read_input_tokens or 0,
                output=usage.output_tokens,
            ),
            model=message.model,
            native=tuple(message.content),
        )

    def _send(self, request: ModelRequest) -> Message:
        deadline = self._clock() + request.timeout_seconds
        for attempt in range(_ATTEMPTS):
            try:
                return self._client.with_options(
                    timeout=max(1.0, deadline - self._clock())
                ).messages.create(
                    model=self._model,
                    max_tokens=request.max_output_tokens,
                    thinking={"type": "adaptive"},
                    output_config={"effort": self._effort},
                    # Tools and system prompt are the same for every ticket; the second marker
                    # caches the conversation so far.
                    system=[
                        {
                            "type": "text",
                            "text": request.system,
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                    cache_control={"type": "ephemeral"},
                    tools=[_tool(spec) for spec in request.tools],
                    messages=[_message(m) for m in request.messages],
                )
            except (anthropic.APIConnectionError, anthropic.APIStatusError) as error:
                pause = 2.0**attempt
                out_of_time = attempt == _ATTEMPTS - 1 or self._clock() + pause >= deadline
                if out_of_time or not _is_transient(error):
                    raise
                self._sleep(pause)
        raise AssertionError("unreachable")


def _is_transient(error: anthropic.APIError) -> bool:
    if isinstance(error, anthropic.APIStatusError):
        return error.status_code in (408, 409, 429) or error.status_code >= 500
    return True


def _tool(spec: ToolSpec) -> ToolParam:
    return {
        "name": spec.name,
        "description": spec.description,
        # Strict mode supports part of JSON Schema. The SDK moves the rest into descriptions, and
        # the gateway still enforces all of it.
        "input_schema": cast("Any", anthropic.transform_schema(cast("Any", spec.input_schema))),
        "strict": True,
    }


def _message(message: LoopMessage) -> MessageParam:
    match message:
        case UserMessage(text):
            return {"role": "user", "content": text}
        case AssistantMessage():
            if not message.native:
                raise ProviderError("cannot continue another provider's conversation")
            return {"role": "assistant", "content": list(message.native)}
        case ToolResultsMessage(results):
            blocks: list[ToolResultBlockParam | TextBlockParam] = [
                {
                    "type": "tool_result",
                    "tool_use_id": call_id,
                    "content": result.content,
                    "is_error": result.status != "ok",
                }
                for call_id, result in results
            ]
            return {"role": "user", "content": blocks}
