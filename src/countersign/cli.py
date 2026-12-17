"""Command line entry point."""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from countersign.agent.providers.anthropic import AnthropicProvider
from countersign.agent.types import Reason, Ticket
from countersign.app import fake_loop, live_loop
from countersign.audit.log import verify
from countersign.config import ConfigError, load_settings, load_stripe_key
from countersign.gateway.ledger import LedgerError
from countersign.policy.schema import PolicyError, load_policy


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="countersign", description="Stripe test mode only.")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("check-config", help="validate the environment without calling Stripe")

    run = commands.add_parser("run", help="work one ticket with Claude (costs money)")
    run.add_argument("ticket", type=Path, help="ticket JSON file")
    run.add_argument(
        "--fake", action="store_true", help="use an in-memory Stripe with the seeded fixtures"
    )

    audit = commands.add_parser("audit", help="audit log tools")
    audit_commands = audit.add_subparsers(dest="audit_command", required=True)
    audit_verify = audit_commands.add_parser("verify", help="check the hash chain")
    audit_verify.add_argument("path", type=Path, nargs="?", default=Path("var/audit.jsonl"))
    audit_verify.add_argument("--expect-head", metavar="HASH", help="detects a truncated log")

    args = parser.parse_args(argv)
    if args.command == "check-config":
        return _check_config()
    if args.command == "run":
        return _run(args.ticket, fake=args.fake)
    return _audit_verify(args.path, args.expect_head)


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
        provider = AnthropicProvider(settings.model)
        loop = fake_loop(settings, provider) if fake else live_loop(settings, os.environ, provider)
    except (ConfigError, PolicyError, LedgerError) as error:
        print(f"Refusing to start: {error}", file=sys.stderr)
        return 2
    result = loop.run(ticket)
    usage = result.usage
    print(f"Outcome: {result.outcome.value} ({result.reason.value})")
    if result.reason is Reason.PROVIDER_ERROR:
        print("Claude gave no usable answer. Is ANTHROPIC_API_KEY set?", file=sys.stderr)
    print(f"Steps: {result.steps}, tool calls: {result.tool_calls}")
    print(
        f"Tokens: {usage.uncached_input} input, {usage.cache_write} cache write, "
        f"{usage.cache_read} cache read, {usage.output} output"
    )
    if result.reply:
        print(f"\n{result.reply}")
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
