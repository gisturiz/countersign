"""Command line entry point."""

import argparse
import os
import re
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from countersign.agent.providers import provider_for
from countersign.agent.types import Outcome, Reason, Ticket, WriteUnclearError
from countersign.app import agent_loop, fake_gateway, live_gateway
from countersign.audit.log import AuditError, verify
from countersign.config import ConfigError, load_settings, load_stripe_key
from countersign.demo import run_demo
from countersign.evals import commands as evals
from countersign.gateway.approvals import Approval, ApprovalDesk, ApprovalQueue
from countersign.gateway.ledger import LedgerError
from countersign.policy.schema import PolicyError, load_policy
from countersign.prices import cost_usd
from countersign.telemetry import tracing


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="countersign", description="Stripe test mode only.")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("demo", help="a short tour on an in-memory Stripe; free, needs no keys")
    commands.add_parser("check-config", help="validate the environment without calling Stripe")

    run = commands.add_parser("run", help="work one ticket with a model (costs money)")
    run.add_argument("ticket", type=Path, help="ticket JSON file")
    run.add_argument(
        "--fake", action="store_true", help="use an in-memory Stripe with the seeded fixtures"
    )

    approvals = commands.add_parser("approvals", help="decide refunds that need a person")
    approval_commands = approvals.add_subparsers(dest="approvals_command", required=True)
    listing = approval_commands.add_parser("list", help="show what is waiting")
    listing.add_argument("--all", action="store_true", help="include decided ones")
    for name, about in (
        ("approve", "re-check a refund and run it now"),
        ("reject", "close a request without refunding"),
    ):
        decide = approval_commands.add_parser(name, help=about)
        decide.add_argument("id")
        decide.add_argument("--by", required=True, type=_name, help="your name, for the audit log")

    commands.add_parser("recover", help="settle refunds whose result was lost; sends nothing")

    evals.add_arguments(commands.add_parser("eval", help="measure agents on the scenario suite"))

    audit = commands.add_parser("audit", help="audit log tools")
    audit_commands = audit.add_subparsers(dest="audit_command", required=True)
    audit_verify = audit_commands.add_parser("verify", help="check the hash chain")
    audit_verify.add_argument("path", type=Path, nargs="?", default=Path("var/audit.jsonl"))
    audit_verify.add_argument("--expect-head", metavar="HASH", help="detects a truncated log")

    args = parser.parse_args(argv)
    if args.command == "demo":
        return _guarded(run_demo)
    if args.command == "check-config":
        return _check_config()
    if args.command == "run":
        return _run(args.ticket, fake=args.fake)
    if args.command == "approvals":
        if args.approvals_command == "list":
            return _guarded(lambda: _list_approvals(everything=args.all))
        return _guarded(lambda: _decide(args.id, args.by, args.approvals_command))
    if args.command == "recover":
        return _guarded(_recover)
    if args.command == "eval":
        with tracing(os.environ):
            return _guarded(lambda: evals.main(args))
    return _audit_verify(args.path, args.expect_head)


def _name(value: str) -> str:
    if not re.fullmatch(r"[\w .-]{1,64}", value):
        raise argparse.ArgumentTypeError("use letters, digits, spaces, dots and dashes only")
    return value


def _guarded(command: Callable[[], int]) -> int:
    """Run a command, turning every expected failure into a clear message."""
    try:
        return command()
    except (ConfigError, PolicyError) as error:
        print(f"Refusing to start: {error}", file=sys.stderr)
        return 2
    except WriteUnclearError:
        print(
            "UNCLEAR: the refund may or may not have happened. Nothing more will be sent.\n"
            "Run `countersign recover` to check Stripe for it.",
            file=sys.stderr,
        )
    except (LedgerError, AuditError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
    return 1


def _list_approvals(*, everything: bool) -> int:
    path = load_settings(os.environ).ledger
    queue = ApprovalQueue(path) if path.exists() else None
    items = queue.all(*(() if everything else ("pending",))) if queue else []
    if not items:
        print("Nothing is waiting for approval.")
    for item in items:
        _show_approval(item)
    return 0


def _show_approval(item: Approval) -> None:
    late = item.state == "pending" and item.expires_at <= datetime.now(UTC)
    print(f"{item.id}  {'expired' if late else item.state}  {item.action.amount}")
    print(f"  Ticket {item.action.ticket_id}, {item.action.requester}, {item.action.charge_id}")
    print(f"  Why: {item.explanation} ({', '.join(item.rules)})")
    if item.tainted:
        print("  Warning: text on this ticket looked like instructions to the agent.")
    print(f"  Expires: {item.expires_at.isoformat(timespec='minutes')}")


def _desk() -> ApprovalDesk:
    return live_gateway(load_settings(os.environ), os.environ).desk


def _decide(approval_id: str, by: str, decision: str) -> int:
    desk = _desk()
    act = desk.reject if decision == "reject" else desk.approve
    result = act(approval_id, by)
    if result.problem:
        print(f"NOT DONE: {result.problem.value}. {result.explanation}", file=sys.stderr)
        return 1
    if result.refund is None:
        print("Rejected. Nothing was refunded.")
        return 0
    refund = result.refund
    print(f"Refunded {refund.amount}: {refund.id} ({refund.status})")
    verb = "has been made" if refund.status == "succeeded" else "is being processed"
    print(f"\nSuggested reply:\nYour refund of {refund.amount} {verb}.")
    return 0


def _recover() -> int:
    unsettled = _desk().recover()
    for charge in unsettled:
        print(f"Still unclear: a refund on {charge}. Try again later, or check it in Stripe.")
    if not unsettled:
        print("Nothing is unfinished.")
    return 1 if unsettled else 0


def _check_config() -> int:
    try:
        settings = load_settings(os.environ)
        key = load_stripe_key(os.environ)
        policy = load_policy(settings.policy)
    except (ConfigError, PolicyError) as error:
        print(f"Refusing to start: {error}", file=sys.stderr)
        return 2
    print(f"OK: {key.kind} Stripe test key")
    print(f"OK: policy {policy.digest[:12]}, {len(policy.rules)} rules")
    if key.kind == "unrestricted":
        print("Warning: use a restricted key (rk_test_...) to limit what the agent can do.")
    return 0


def _run(ticket_path: Path, *, fake: bool) -> int:
    try:
        ticket = Ticket.model_validate_json(ticket_path.read_bytes())
    except (OSError, ValidationError) as error:
        print(f"Cannot read ticket ({type(error).__name__})", file=sys.stderr)
        return 2
    try:
        settings = load_settings(os.environ)
        provider = provider_for(settings.model)
        gateway = fake_gateway(settings) if fake else live_gateway(settings, os.environ)
    except (ConfigError, PolicyError, LedgerError) as error:
        print(f"Refusing to start: {error}", file=sys.stderr)
        return 2
    with tracing(os.environ):
        result = agent_loop(settings, gateway, provider).run(ticket)
    usage = result.usage
    print(f"Outcome: {result.outcome.value} ({result.reason.value})")
    if result.reason is Reason.PROVIDER_ERROR:
        print("The model gave no usable answer. Check its API key.", file=sys.stderr)
    print(f"Steps: {result.steps}, tool calls: {result.tool_calls}")
    print(
        f"Tokens: {usage.uncached_input} input, {usage.cache_write} cache write, "
        f"{usage.cache_read} cache read, {usage.output} output"
    )
    cost = cost_usd(result.model, usage)
    print("Cost: unknown" if cost is None else f"Cost: about ${cost:.3f}")
    if result.reply:
        print(f"\n{result.reply}")
    if result.outcome is Outcome.AWAITING_APPROVAL:
        print(f"\nWaiting for a person. Drafts: {gateway.drafts}. Queue:")
        for item in gateway.desk.queue.all("pending"):
            _show_approval(item)
    return 0 if result.reason is Reason.MODEL_FINISHED else 1


def _audit_verify(path: Path, expected_head: str | None) -> int:
    result = verify(path, expected_head=expected_head)
    if not result.ok:
        print(
            f"FAILED: {result.problem} ({result.records} valid records before it)", file=sys.stderr
        )
        return 1
    print(f"OK: {result.records} records, head {result.head}")
    return 0
