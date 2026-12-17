from decimal import Decimal

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from countersign.agent.budgets import Usage
from countersign.agent.loop import AgentLoop
from countersign.agent.providers.scripted import ScriptedProvider
from countersign.agent.types import ToolCall
from countersign.prices import cost_usd, is_priced
from countersign.telemetry import tracing
from tests.conftest import Desk
from tests.fakes import calls, finish


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    return exporter


def test_spans_hold_counts_but_no_text(desk: Desk, spans: InMemorySpanExporter) -> None:
    lookup = ToolCall("c", "get_charge", {"charge_id": desk.ids.charges["small_paid"]})
    provider = ScriptedProvider([calls(lookup), calls(finish("resolved", reply="Private words."))])
    ticket = desk.open(body="I am Alice, alice@example.com")._ticket  # pyright: ignore[reportPrivateUsage]
    AgentLoop(provider, desk.gateway, desk.gateway.audit).run(ticket)
    found = spans.get_finished_spans()
    assert [s.name for s in found] == ["chat", "execute_tool", "chat", "invoke_agent countersign"]
    root = found[-1]
    assert root.context is not None
    parents = {s.parent.span_id for s in found[:-1] if s.parent}
    assert parents == {root.context.span_id}
    assert root.attributes is not None
    assert root.attributes["countersign.outcome"] == "resolved"
    assert root.attributes["gen_ai.usage.input_tokens"] == 200
    text = " ".join(s.to_json() for s in found).lower()
    assert "alice" not in text
    assert "private" not in text


def test_errors_are_recorded_by_type_only(desk: Desk, spans: InMemorySpanExporter) -> None:
    ticket = desk.open()._ticket  # pyright: ignore[reportPrivateUsage]
    AgentLoop(ScriptedProvider([]), desk.gateway, desk.gateway.audit).run(ticket)
    chat = spans.get_finished_spans()[0]
    assert dict(chat.attributes or {})["error.type"] == "ScriptExhaustedError"
    assert not chat.events


def test_tracing_is_off_by_default() -> None:
    before = trace.get_tracer_provider()
    with tracing({}):
        assert trace.get_tracer_provider() is before


def test_cost() -> None:
    usage = Usage(uncached_input=1_000, cache_write=1_000, cache_read=10_000, output=1_000)
    assert cost_usd("claude-opus-5-5", usage) == Decimal("0.031")
    assert cost_usd("gpt-6.3-astra-2026-12-01", usage) == Decimal("0.062")
    assert not is_priced("gpt-unknown")
