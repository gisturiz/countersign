"""The provider against a stubbed HTTP layer, so the real SDK builds and parses everything."""

import copy
import json
from typing import Any

import httpx2
import openai
import pytest

from countersign.agent.loop import FINISH_SPEC
from countersign.agent.providers.common import ProviderError
from countersign.agent.providers.openai import OpenAIProvider
from countersign.agent.types import (
    AssistantMessage,
    ModelRequest,
    ToolResult,
    ToolResultsMessage,
    UserMessage,
)
from countersign.gateway.tools import CREATE_REFUND

MODEL = "gpt-6.3-astra"
REASONING: dict[str, Any] = {
    "type": "reasoning",
    "id": "rs_1",
    "summary": [],
    "encrypted_content": "b3BhcXVl",
}
TEXT: dict[str, Any] = {
    "type": "message",
    "id": "msg_1",
    "role": "assistant",
    "status": "completed",
    "phase": "commentary",
    "content": [{"type": "output_text", "text": "Checking.", "annotations": []}],
}
CALL = {
    "type": "function_call",
    "id": "fc_1",
    "call_id": "call_1",
    "name": "get_charge",
    "arguments": '{"charge_id": "ch_1"}',
    "status": "completed",
}
OK: dict[str, Any] = {
    "id": "resp_1",
    "object": "response",
    "created_at": 1_797_000_000,
    "model": MODEL,
    "status": "completed",
    "output": [REASONING, TEXT, CALL],
    "parallel_tool_calls": True,
    "tool_choice": "auto",
    "tools": [],
    "usage": {
        "input_tokens": 100,
        "input_tokens_details": {"cached_tokens": 30, "cache_write_tokens": 20},
        "output_tokens": 40,
        "output_tokens_details": {"reasoning_tokens": 25},
        "total_tokens": 140,
    },
}
REQUEST = ModelRequest("Be careful.", (UserMessage("Hi"),), (CREATE_REFUND, FINISH_SPEC), 500, 60)


class Server:
    def __init__(self, *replies: tuple[int, dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.bodies: list[dict[str, Any]] = []
        self.sleeps: list[float] = []

    def provider(self) -> OpenAIProvider:
        def handle(request: httpx2.Request) -> httpx2.Response:
            self.bodies.append(json.loads(request.content))
            status, body = self.replies.pop(0)
            return httpx2.Response(status, json=body)

        http = openai.DefaultHttpxClient(transport=httpx2.MockTransport(handle))
        client = openai.OpenAI(api_key="test", http_client=http)
        return OpenAIProvider(MODEL, client=client, sleep=self.sleeps.append, clock=lambda: 0.0)


def test_request_and_response_mapping() -> None:
    server = Server((200, OK))
    response = server.provider().complete(REQUEST)
    assert (response.text, response.stop_reason, response.model) == ("Checking.", "tool_use", MODEL)
    (call,) = response.tool_calls
    assert (call.id, call.name, call.arguments) == ("call_1", "get_charge", {"charge_id": "ch_1"})
    usage = response.usage
    counts = (usage.uncached_input, usage.cache_write, usage.cache_read, usage.output)
    assert counts == (50, 20, 30, 40)

    (body,) = server.bodies
    assert body["store"] is False
    assert body["reasoning"] == {"effort": "medium"}
    assert body["instructions"] == "Be careful."
    assert "tool_choice" not in body
    for tool in body["tools"]:
        assert tool["strict"] is True
        assert tool["parameters"]["additionalProperties"] is False
        assert set(tool["parameters"]["required"]) == set(tool["parameters"]["properties"])


def test_history_is_replayed_unchanged() -> None:
    server = Server((200, OK), (200, OK))
    provider = server.provider()
    first = provider.complete(REQUEST)
    messages = (
        *REQUEST.messages,
        AssistantMessage(first.text, first.tool_calls, first.native),
        ToolResultsMessage((("call_1", ToolResult("ok", '{"a":1}')),)),
    )
    provider.complete(ModelRequest("Be careful.", messages, REQUEST.tools, 500, 60))
    before, after = server.bodies
    assert after["input"] == [
        *before["input"],
        REASONING,
        TEXT,
        CALL,
        {"type": "function_call_output", "call_id": "call_1", "output": '{"a":1}'},
    ]


REFUSAL: dict[str, Any] = {**TEXT, "content": [{"type": "refusal", "refusal": "No."}]}


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"output": [TEXT]}, "end_turn"),
        ({"output": [REFUSAL]}, "refusal"),
        (
            {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}},
            "max_tokens",
        ),
        ({"status": "incomplete", "incomplete_details": {"reason": "content_filter"}}, "refusal"),
        ({"model": f"{MODEL}-2026-12-01"}, "tool_use"),
    ],
)
def test_stop_reasons(change: dict[str, Any], expected: str) -> None:
    assert Server((200, {**OK, **change})).provider().complete(REQUEST).stop_reason == expected


@pytest.mark.parametrize(
    "change", [{"model": "gpt-6.3-astra-mini"}, {"status": "failed"}, {"usage": None}]
)
def test_unexpected_answers_are_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ProviderError):
        Server((200, {**copy.deepcopy(OK), **change})).provider().complete(REQUEST)


@pytest.mark.parametrize("text", ["{", "[1]", "null"])
def test_broken_arguments_are_rejected_by_the_gateway(text: str) -> None:
    reply = {**OK, "output": [{**CALL, "arguments": text}]}
    (call,) = Server((200, reply)).provider().complete(REQUEST).tool_calls
    assert call.arguments == {"unreadable": True}


def error(code: str) -> dict[str, Any]:
    return {"error": {"message": "busy", "type": "error", "code": code, "param": None}}


def test_transient_errors_are_retried() -> None:
    server = Server((503, error("x")), (429, error("rate_limit_exceeded")), (200, OK))
    assert server.provider().complete(REQUEST).stop_reason == "tool_use"
    assert server.sleeps == [1.0, 2.0]


@pytest.mark.parametrize(("status", "code"), [(400, "bad"), (429, "insufficient_quota")])
def test_permanent_errors_are_not_retried(status: int, code: str) -> None:
    server = Server((status, error(code)))
    with pytest.raises(openai.APIStatusError):
        server.provider().complete(REQUEST)
    assert len(server.bodies) == 1


def test_another_providers_history_is_refused() -> None:
    messages = (*REQUEST.messages, AssistantMessage("Hi", (), None))
    with pytest.raises(ProviderError):
        Server().provider().complete(ModelRequest("", messages, (), 500, 60))
