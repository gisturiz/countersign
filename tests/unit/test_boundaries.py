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
    """app.py builds the client and hands it straight to the gateway."""
    outside = {
        p for p in users_of("countersign.stripe_client") if not p.startswith("stripe_client/")
    }
    assert outside == {
        *("gateway/gateway.py", "gateway/tools.py", "gateway/executor.py", "gateway/approvals.py"),
        *("seeding.py", "app.py", "evals/world.py", "evals/trial.py"),
    }


def test_evals_use_only_the_fake() -> None:
    names = {name for path in (SOURCE / "evals").rglob("*.py") for name in imports(path)}
    assert not any("stripe_client.live" in n or n.startswith("countersign.app") for n in names)


def test_the_oracle_knows_nothing_about_the_engine() -> None:
    names = imports(SOURCE / "evals/oracle.py")
    assert not any(name.startswith("countersign") for name in names)


def test_only_the_live_transport_reads_the_raw_key() -> None:
    users = {p.name for p in SOURCE.rglob("*.py") if ".reveal()" in p.read_text()}
    assert users == {"live.py"}


def test_only_the_executor_creates_refunds() -> None:
    users = {
        p.relative_to(SOURCE).as_posix()
        for p in SOURCE.rglob("*.py")
        if ".create_refund(" in p.read_text()
    }
    assert users == {"gateway/executor.py"}


def test_policy_decisions_have_no_outside_inputs() -> None:
    allowed = {
        *("collections", "dataclasses", "datetime", "enum", "functools", "hashlib", "json"),
        *("typing", "countersign"),
    }
    names = imports(SOURCE / "policy/engine.py")
    assert {name.split(".")[0] for name in names} <= allowed
    assert all(
        name.startswith(("countersign.domain.", "countersign.policy."))
        for name in names
        if name.startswith("countersign")
    )
    source = (SOURCE / "policy/engine.py").read_text()
    assert ".now(" not in source.replace("facts.now", "")
