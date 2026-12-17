import json
import os
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path

import pytest

from countersign.audit.log import GENESIS, AuditError, AuditLog, verify
from countersign.cli import main
from tests.fakes import BODY, TEST_SECRET


@pytest.fixture
def log(tmp_path: Path) -> Path:
    path = tmp_path / "audit.jsonl"
    audit = AuditLog(path)
    for number in range(4):
        audit.append("tool_result", "T-1", {"n": number, "pad": "é" * 3000})
    return path


def lines(path: Path) -> list[bytes]:
    return path.read_bytes().splitlines(keepends=True)


def test_intact_log_verifies(log: Path) -> None:
    result = verify(log)
    assert result.ok
    assert result.records == 4
    assert log.stat().st_mode & 0o777 == 0o600


TAMPERING: dict[str, Callable[[list[bytes]], list[bytes]]] = {
    "edit": lambda x: [x[0], x[1].replace(b'"n":1', b'"n":9'), *x[2:]],
    "delete-middle": lambda x: [x[0], *x[2:]],
    "delete-first": lambda x: x[1:],
    "reorder": lambda x: [x[0], x[2], x[1], x[3]],
    "duplicate": lambda x: [x[0], x[0], *x[1:]],
    "partial-last": lambda x: [*x[:3], x[3][:-5]],
    "blank-line": lambda x: [x[0], b"\n", *x[1:]],
    "duplicate-key": lambda x: [x[0].replace(b'{"at"', b'{"seq":7,"at"', 1), *x[1:]],
    "reformat": lambda x: [x[0].replace(b":", b": ", 1), *x[1:]],
}


@pytest.mark.parametrize("tamper", TAMPERING.values(), ids=TAMPERING.keys())
def test_tampering_is_detected(log: Path, tamper: Callable[[list[bytes]], list[bytes]]) -> None:
    original = log.read_bytes()
    log.write_bytes(b"".join(tamper(lines(log))))
    assert log.read_bytes() != original
    assert not verify(log).ok
    assert main(["audit", "verify", str(log)]) == 1


def test_truncation_needs_an_external_head(log: Path) -> None:
    head = verify(log).head
    log.write_bytes(b"".join(lines(log)[:-1]))
    assert verify(log).ok  # the documented limitation
    assert not verify(log, expected_head=head).ok


def test_missing_log_is_a_failure(tmp_path: Path) -> None:
    assert not verify(tmp_path / "none.jsonl").ok


def test_empty_log_is_valid(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.touch()
    assert verify(path).head == GENESIS


def test_refuses_to_extend_a_damaged_log(log: Path) -> None:
    damaged = log.read_bytes()[:-5]
    log.write_bytes(damaged)
    with pytest.raises(AuditError):
        AuditLog(log).append("tool_result", "T-1", {})
    assert log.read_bytes() == damaged


def test_failed_write_is_rolled_back(log: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = log.read_bytes()

    def broken(fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", broken)
    with pytest.raises(AuditError):
        AuditLog(log).append("tool_result", "T-1", {})
    assert log.read_bytes() == before


def test_unserialisable_payload_is_rejected(log: Path) -> None:
    before = log.read_bytes()
    with pytest.raises(AuditError):
        AuditLog(log).append("tool_result", "T-1", {"x": float("nan")})
    assert log.read_bytes() == before


def test_secrets_are_masked(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    AuditLog(path).append(
        "tool_result",
        TEST_SECRET,
        {"a": [f"key={TEST_SECRET}"], TEST_SECRET: {"b": "sk-" + "ant-" + BODY}},
    )
    assert BODY not in path.read_text()
    assert json.loads(path.read_text())["payload"]["a"] == ["key=[SECRET]"]
    assert verify(path).ok


def _append_many(path: Path) -> None:
    for number in range(25):
        AuditLog(path).append("tool_result", "T-1", {"n": number})


def test_concurrent_processes_keep_one_chain(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    with ProcessPoolExecutor(4, mp_context=get_context("spawn")) as pool:
        list(pool.map(_append_many, [path] * 4))
    result = verify(path)
    assert result.ok
    assert result.records == 100
