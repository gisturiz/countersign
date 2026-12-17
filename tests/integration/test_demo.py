"""The `--fake` setup as the CLI builds it, with the real clock."""

import json
from pathlib import Path

from countersign.agent.types import Ticket, ToolCall
from countersign.app import fake_gateway
from countersign.config import load_settings


def test_dispute_in_the_demo_can_still_be_drafted(tmp_path: Path) -> None:
    settings = load_settings({"COUNTERSIGN_AUDIT_LOG": str(tmp_path / "audit.jsonl")})
    ticket = Ticket.model_validate_json(Path("examples/tickets/dispute-on-fake.json").read_bytes())
    gateway = fake_gateway(settings)
    arguments = {"dispute_id": "du_fake0002", "argument": "It was delivered."}
    call = ToolCall("d", "save_evidence_draft", {**arguments})
    result = gateway.open(ticket).execute(call)
    assert json.loads(result.content)["status"] == "draft_saved"
