"""Seed synthetic fixtures into Stripe test mode.

uv run --env-file .env.seed python scripts/seed_fixtures.py
"""

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

from countersign.config import SEED_KEY, ConfigError, StripeTestKey
from countersign.seeding import Seeder, SeedError
from countersign.stripe_client.live import LiveTransport
from countersign.stripe_client.transport import RetryingTransport, StripeError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", default="v1", help="a new name creates a fresh set of fixtures")
    parser.add_argument("--no-payouts", action="store_true", help="skip the part needing Connect")
    parser.add_argument("--out", type=Path, default=Path("var"))
    args = parser.parse_args()
    if not args.set.isalnum():
        parser.error("--set must be letters and digits")
    try:
        key = StripeTestKey(os.environ.get(SEED_KEY, ""), SEED_KEY)
        seeder = Seeder(RetryingTransport(LiveTransport(key)), args.set, report=print)
        manifest = seeder.run(payouts=not args.no_payouts)
    except (ConfigError, SeedError, StripeError) as error:
        print(f"Seeding stopped: {type(error).__name__}: {error}", file=sys.stderr)
        print("It is safe to fix the cause and run this again.", file=sys.stderr)
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "fixtures.json").write_text(json.dumps(asdict(manifest), indent=2) + "\n")
    manifest.orders().save(args.out / "orders.json")
    print(f"Done. IDs are in {args.out / 'fixtures.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
