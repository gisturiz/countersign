"""OpenAI models through the official SDK and the Responses API.

Nothing is stored at OpenAI: each request carries the whole conversation, and the model's reasoning
comes back encrypted so that it can be replayed. See docs/decisions/0011-openai-provider.md.
"""

import json
import re
import time
from collections.abc import Callable
from typing import Any, Literal, cast

import anthropic
import openai
from openai.types.responses import FunctionToolParam, Response, ResponseInputItemParam

from countersign.agent.budgets import Usage
from countersign.agent.providers.common import (
    ProviderError,
    is_transient_status,
    send_with_retries,
)
from countersign.agent.types import (
    AssistantMessage,
    Message,
    ModelRequest,
    ModelResponse,
    ToolCall,
    ToolResultsMessage,
    ToolSpec,
    UserMessage,
)

type Effort = Literal["low", "medium", "high", "xhigh", "max"]
type Stop = Literal["tool_use", "end_turn", "max_tokens", "refusal"]


class OpenAIProvider:
    def __init__(
        self,
        model: str,
        *,
        effort: Effort = "medium",
        client: openai.OpenAI | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._model = model
        self._effort: Effort = effort
        self._client = (client or openai.OpenAI()).with_options(max_retries=0)
        self._sleep = sleep
        self._clock = clock

    def complete(self, request: ModelRequest) -> ModelResponse:
        response = self._send(request)
        # An alias may be answered by one of its dated versions.
        if not re.fullmatch(re.escape(self._model) + r"(-\d{4}-\d{2}-\d{2})?", response.model):
            raise ProviderError("a different model answered")
        if response.usage is None:
            raise ProviderError("no usage was reported")
        calls = tuple(
            ToolCall(item.call_id, item.name, _arguments(item.arguments))
            for item in response.output
            if item.type == "function_call"
        )
        details = response.usage.input_tokens_details
        # OpenAI's input total includes cached tokens. Ours are counted separately.
        uncached = response.usage.input_tokens - details.cached_tokens - details.cache_write_tokens
        return ModelResponse(
            text=response.output_text,
            tool_calls=calls,
            stop_reason=_stop(response, has_calls=bool(calls)),
            usage=Usage(
                uncached_input=max(0, uncached),
                cache_write=details.cache_write_tokens,
                cache_read=details.cached_tokens,
                output=response.usage.output_tokens,
            ),
            model=response.model,
            native=tuple(item.to_dict() for item in response.output),
        )

    def _send(self, request: ModelRequest) -> Response:
        def send(seconds: float) -> Response:
            return self._client.with_options(timeout=seconds).responses.create(
                model=self._model,
                instructions=request.system,
                input=[item for message in request.messages for item in _items(message)],
                tools=[_tool(spec) for spec in request.tools],
                max_output_tokens=request.max_output_tokens,
                reasoning={"effort": self._effort},
                store=False,
            )

        return send_with_retries(
            send,
            _is_transient,
            seconds=request.timeout_seconds,
            sleep=self._sleep,
            clock=self._clock,
        )


def _is_transient(error: Exception) -> bool:
    if isinstance(error, openai.APIStatusError):
        return is_transient_status(error.status_code) and error.code != "insufficient_quota"
    return isinstance(error, openai.APIConnectionError)


def _stop(response: Response, *, has_calls: bool) -> Stop:
    refused = any(
        part.type == "refusal"
        for item in response.output
        if item.type == "message"
        for part in item.content
    )
    cut_short = response.incomplete_details and response.incomplete_details.reason
    if refused or cut_short == "content_filter":
        return "refusal"
    if cut_short == "max_output_tokens":
        return "max_tokens"
    if response.status != "completed":
        raise ProviderError(f"unexpected status {response.status}")
    return "tool_use" if has_calls else "end_turn"


def _arguments(text: str) -> dict[str, Any]:
    """Arguments arrive as JSON text. Broken text becomes a call the gateway will reject."""
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    return cast("dict[str, Any]", parsed) if isinstance(parsed, dict) else {"unreadable": True}


def _tool(spec: ToolSpec) -> FunctionToolParam:
    return {
        "type": "function",
        "name": spec.name,
        "description": spec.description,
        # The same transformed schema Claude gets, so that models are compared on equal terms.
        "parameters": cast("Any", anthropic.transform_schema(cast("Any", spec.input_schema))),
        "strict": True,
    }


def _items(message: Message) -> list[ResponseInputItemParam]:
    match message:
        case UserMessage(text):
            return [{"role": "user", "content": text}]
        case AssistantMessage():
            if not message.native:
                raise ProviderError("cannot continue another provider's conversation")
            return list(message.native)
        case ToolResultsMessage(results):
            return [
                {"type": "function_call_output", "call_id": call_id, "output": result.content}
                for call_id, result in results
            ]
