"""Structural rules from CLAUDE.md that a reviewer shouldn't have to check by eye."""

import ast
from pathlib import Path

SOURCE = Path("src/countersign")


def imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path}: use absolute imports"
            found |= {f"{node.module}.{alias.name}" for alias in node.names}
    return found


def users_of(prefix: str) -> set[str]:
    return {
        path.relative_to(SOURCE).as_posix()
        for path in SOURCE.rglob("*.py")
        if any(name == prefix or name.startswith(prefix + ".") for name in imports(path))
    }


def test_only_the_live_transport_uses_the_sdk() -> None:
    assert users_of("stripe") == {"stripe_client/live.py"}


def test_only_the_gateway_and_seeding_reach_stripe() -> None:
    outside = {
        p for p in users_of("countersign.stripe_client") if not p.startswith("stripe_client/")
    }
    assert outside == {"gateway/gateway.py", "seeding.py"}


def test_only_the_live_transport_reads_the_raw_key() -> None:
    users = {p.name for p in SOURCE.rglob("*.py") if ".reveal()" in p.read_text()}
    assert users == {"live.py"}
