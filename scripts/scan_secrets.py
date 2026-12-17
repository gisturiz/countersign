"""Fail if any file git tracks, or would add, contains something shaped like an API key."""

import subprocess
import sys
from pathlib import Path

from countersign.secrets import SECRET_PATTERN


def main() -> int:
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    )
    found = False
    for name in sorted(filter(None, listing.stdout.split("\0"))):
        path = Path(name)
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            if SECRET_PATTERN.search(line):
                print(f"{name}:{number}: looks like an API key", file=sys.stderr)
                found = True
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
