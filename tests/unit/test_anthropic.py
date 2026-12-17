"""The provider against a stubbed HTTP layer, so the real SDK builds and parses everything."""

import copy
import json
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import pytest

from countersign.agent.loop import FINISH_SPEC
from countersign.agent.providers.anthropic import AnthropicProvider
from countersign.agent.providers.common import ProviderError
from countersign.agent.types import (
    AssistantMessage,
    ModelRequest,
    ToolResult,
    ToolResultsMessage,
    UserMessage,
)
from countersign.gateway.tools import CREATE_REFUND

MODEL = "claude-opus-5-5"
THINKING = {"type": "thinking", "thinking": "", "signature": "c2ln"}
CALL = {"type": "tool_use", "id": "tu_1", "name": "get_charge", "input": {"charge_id": "ch_1"}}
OK: dict[str, Any] = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": MODEL,
    "content": [THINKING, {"type": "text", "text": "Checking."}, CALL],
    "stop_reason": "tool_use",
    "stop_sequence": None,
    "usage": {
        "input_tokens": 10,
        "cache_creation_input_tokens": 20,
        "cache_read_input_tokens": 30,
        "output_tokens": 40,
    },
}
REQUEST = ModelRequest("Be careful.", (UserMessage("Hi"),), (CREATE_REFUND, FINISH_SPEC), 500, 60)


class Server:
    def __init__(self, *replies: tuple[int, dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.bodies: list[dict[str, Any]] = []
        self.sleeps: list[float] = []

    def provider(self, clock: Callable[[], float] = lambda: 0.0) -> AnthropicProvider:
        def handle(request: httpx2.Request) -> httpx2.Response:
            self.bodies.append(json.loads(request.content))
            status, body = self.replies.pop(0)
            return httpx2.Response(status, json=body)

        http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handle))
        client = anthropic.Anthropic(api_key="test", http_client=http)
        return AnthropicProvider(MODEL, client=client, sleep=self.sleeps.append, clock=clock)


def test_request_and_response_mapping() -> None:
    server = Server((200, OK))
    response = server.provider().complete(REQUEST)
    assert (response.text, response.stop_reason, response.model) == ("Checking.", "tool_use", MODEL)
    assert [(c.id, c.name, c.arguments) for c in response.tool_calls] == [
        ("tu_1", "get_charge", {"charge_id": "ch_1"})
    ]
    usage = response.usage
    assert (usage.uncached_input, usage.cache_write, usage.cache_read, usage.output) == (
        *(10, 20, 30),
        40,
    )

    (body,) = server.bodies
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "medium"}
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert not {"temperature", "top_p", "top_k", "tool_choice"} & set(body)
    for tool in body["tools"]:
        assert tool["strict"] is True
        assert tool["input_schema"]["additionalProperties"] is False
        assert set(tool["input_schema"]["required"]) == set(tool["input_schema"]["properties"])


def test_history_is_replayed_unchanged() -> None:
    server = Server((200, OK), (200, OK))
    provider = server.provider()
    first = provider.complete(REQUEST)
    messages = (
        *REQUEST.messages,
        AssistantMessage(first.text, first.tool_calls, first.native),
        ToolResultsMessage((("tu_1", ToolResult("failed", "{}")),)),
    )
    provider.complete(ModelRequest("Be careful.", messages, REQUEST.tools, 500, 60))
    before, after = server.bodies
    assert after["messages"][:1] == before["messages"]
    assert after["messages"][1]["content"] == OK["content"]
    (result,) = after["messages"][2]["content"]
    assert (result["tool_use_id"], result["is_error"]) == ("tu_1", True)
    assert (after["system"], after["tools"]) == (before["system"], before["tools"])


@pytest.mark.parametrize(
    ("reason", "mapped"),
    [("refusal", "refusal"), ("max_tokens", "max_tokens"), ("stop_sequence", "end_turn")],
)
def test_stop_reasons(reason: str, mapped: str) -> None:
    reply: dict[str, Any] = {**OK, "stop_reason": reason, "content": []}
    assert Server((200, reply)).provider().complete(REQUEST).stop_reason == mapped


@pytest.mark.parametrize("change", [{"model": "claude-other"}, {"stop_reason": "pause_turn"}])
def test_unexpected_answers_are_refused(change: dict[str, str]) -> None:
    reply = {**copy.deepcopy(OK), **change}
    with pytest.raises(ProviderError):
        Server((200, reply)).provider().complete(REQUEST)


ERROR = {"type": "error", "error": {"type": "api_error", "message": "busy"}}


def test_transient_errors_are_retried() -> None:
    server = Server((529, ERROR), (429, ERROR), (200, OK))
    assert server.provider().complete(REQUEST).stop_reason == "tool_use"
    assert server.sleeps == [1.0, 2.0]


def test_bad_requests_are_not_retried() -> None:
    server = Server((400, ERROR))
    with pytest.raises(anthropic.BadRequestError):
        server.provider().complete(REQUEST)
    assert len(server.bodies) == 1


def test_retries_stop_at_the_deadline() -> None:
    times = iter([0.0, 0.0, 59.5])
    server = Server((529, ERROR), (200, OK))
    with pytest.raises(anthropic.APIStatusError):
        server.provider(clock=lambda: next(times)).complete(REQUEST)
    assert server.sleeps == []
