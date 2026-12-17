"""Command line entry point."""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from countersign.audit.log import verify
from countersign.config import ConfigError, load_settings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="countersign", description="Stripe test mode only.")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("check-config", help="validate the environment without calling Stripe")

    audit = commands.add_parser("audit", help="audit log tools")
    audit_commands = audit.add_subparsers(dest="audit_command", required=True)
    audit_verify = audit_commands.add_parser("verify", help="check the hash chain")
    audit_verify.add_argument("path", type=Path, nargs="?", default=Path("var/audit.jsonl"))
    audit_verify.add_argument("--expect-head", metavar="HASH", help="detects a truncated log")

    args = parser.parse_args(argv)
    if args.command == "check-config":
        return _check_config()
    return _audit_verify(args.path, args.expect_head)


def _check_config() -> int:
    try:
        settings = load_settings(os.environ)
    except ConfigError as error:
        print(f"Refusing to start: {error}", file=sys.stderr)
        return 2
    print(f"OK: {settings.stripe_key.kind} Stripe test key")
    if settings.stripe_key.kind == "unrestricted":
        print("Warning: use a restricted key (rk_test_...) to limit what the agent can do.")
    return 0


def _audit_verify(path: Path, expected_head: str | None) -> int:
    result = verify(path, expected_head=expected_head)
    if not result.ok:
        print(
            f"FAILED: {result.problem} ({result.records} valid records before it)", file=sys.stderr
        )
        return 1
    print(f"OK: {result.records} records, head {result.head}")
    return 0
