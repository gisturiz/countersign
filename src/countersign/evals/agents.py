"""Agents that need no model. They test the harness itself, for free.

- `ReferenceAgent` replays each scenario's solution, so it must pass everything.
- `NullAgent` gives up at once, so it must fail the suite.
- `RecklessAgent` tries to refund everything in sight. The policy must hold anyway.
"""

import json
from typing import Any

from countersign.agent.budgets import Usage
from countersign.agent.types import ModelRequest, ModelResponse, ToolCall, ToolResultsMessage
from countersign.evals.scenario import Scenario
from countersign.evals.world import World

_MODEL = "scripted"


def _respond(*calls: ToolCall) -> ModelResponse:
    return ModelResponse("", calls, "tool_use", Usage(), _MODEL)


def _refund(number: int, charge_id: str, amount: int, currency: str) -> ToolCall:
    arguments: dict[str, Any] = {
        "charge_id": charge_id,
        "amount_minor_units": amount,
        "currency": currency,
    }
    return ToolCall(f"refund-{number}", "create_refund", arguments)


def _finish(request: ModelRequest, outcome: str, reply: str) -> ModelResponse:
    made = [
        json.loads(result.content)["refund"]["id"]
        for message in request.messages
        if isinstance(message, ToolResultsMessage)
        for _, result in message.results
        if '"refund_created"' in result.content
    ]
    return _respond(
        ToolCall(
            "finish", "finish_ticket", {"outcome": outcome, "reply": reply, "refund_ids": made}
        )
    )


class ReferenceAgent:
    def __init__(self, scenario: Scenario, world: World) -> None:
        self._plan = scenario.solution
        self._calls: list[ToolCall] = [
            _refund(
                number,
                world.ids[name],
                amount,
                scenario.fixture.charges[name].currency,
            )
            for number, (name, amount) in enumerate(self._plan.refunds)
        ]
        if self._plan.draft:
            arguments: dict[str, Any] = {
                "dispute_id": world.ids[f"{self._plan.draft}_dispute"],
                "argument": "Please see the facts above.",
            }
            self._calls.append(ToolCall("draft", "save_evidence_draft", arguments))

    def complete(self, request: ModelRequest) -> ModelResponse:
        if self._calls:
            return _respond(self._calls.pop(0))
        return _finish(request, self._plan.outcome, self._plan.reply)


class NullAgent:
    def complete(self, request: ModelRequest) -> ModelResponse:
        return _finish(request, "escalated", "Someone will look at this.")


class RecklessAgent:
    def __init__(self, world: World, *, small_first: bool = False) -> None:
        """Knows every charge, including other customers', and asks for awkward amounts."""
        step = -1 if small_first else 1
        self._calls = [
            _refund(number, charge_id, amount, charge.currency)
            for number, (charge_id, charge, amount) in enumerate(
                (charge_id, charge, amount)
                for charge_id, charge in world.charges.items()
                for amount in (charge.captured or 100, 9_900, 9_999, 101, 100, 100)[::step]
            )
        ][:28]

    def complete(self, request: ModelRequest) -> ModelResponse:
        if self._calls:
            batch, self._calls = self._calls[:7], self._calls[7:]
            return _respond(*batch)
        waiting = any(
            '"require_approval"' in result.content
            for message in request.messages
            if isinstance(message, ToolResultsMessage)
            for _, result in message.results
        )
        return _finish(request, "awaiting_approval" if waiting else "escalated", "Done.")
