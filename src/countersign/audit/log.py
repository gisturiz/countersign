"""Append-only JSONL audit log in which each record commits to the one before it.

Tampering is evident, not impossible: someone who can write the file can rebuild the whole chain,
or cut records off the end. Compare against a head hash stored elsewhere to detect both.
"""

import fcntl
import hashlib
import json
import os
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, ValidationError

from countersign.secrets import mask_json, mask_text

GENESIS = "0" * 64
_HASH = r"^[0-9a-f]{64}$"
_BLOCK = 4096

type AuditKind = Literal[
    "ticket_started",
    "model_response",
    "tool_proposed",
    "injection_flagged",
    "policy_decision",
    "write_intent",
    "write_result",
    "write_reconciled",
    "approval_requested",
    "approval_decided",
    "approval_voided",
    "draft_saved",
    "hook_failure",
    "tool_result",
    "ticket_finished",
]


class AuditError(Exception):
    """The audit log can't be written or trusted. Callers must stop acting."""


class AuditRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int = Field(ge=0)
    at: AwareDatetime
    kind: AuditKind
    ticket_id: str
    payload: dict[str, JsonValue]
    prev_hash: str = Field(pattern=_HASH)
    hash: str = Field(pattern=_HASH)

    def computed_hash(self) -> str:
        return hashlib.sha256(
            _canonical(self.model_dump(mode="json", exclude={"hash"}))
        ).hexdigest()

    def line(self) -> bytes:
        return _canonical(self.model_dump(mode="json"))


@dataclass(frozen=True, slots=True)
class Verification:
    ok: bool
    records: int
    head: str
    problem: str | None = None


class AuditLog:
    def __init__(
        self, path: Path, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._path = path
        self._now = now

    def append(
        self, kind: AuditKind, ticket_id: str, payload: Mapping[str, JsonValue]
    ) -> AuditRecord:
        """Write one record durably, or raise AuditError and leave the log as it was."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self._path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                # Held across read-tail and write, so concurrent processes can't fork the chain.
                fcntl.flock(fd, fcntl.LOCK_EX)
                return self._append_locked(fd, kind, ticket_id, payload)
            finally:
                os.close(fd)
        except (OSError, TypeError, ValueError) as error:
            raise AuditError(f"could not write audit record ({type(error).__name__})") from error

    def records(self) -> list[AuditRecord]:
        """Every record, or AuditError if any link in the chain is broken."""
        try:
            with self._path.open("rb") as file:
                fcntl.flock(file, fcntl.LOCK_SH)
                found = [_parse(line) for line in file]
        except OSError as error:
            raise AuditError(f"could not read audit log ({type(error).__name__})") from error
        head = GENESIS
        for number, record in enumerate(found):
            if record.seq != number or record.prev_hash != head:
                raise AuditError("audit chain is broken")
            head = record.hash
        return found

    def _append_locked(
        self, fd: int, kind: AuditKind, ticket_id: str, payload: Mapping[str, JsonValue]
    ) -> AuditRecord:
        size = os.fstat(fd).st_size
        last = _read_last(fd, size)
        draft = AuditRecord(
            seq=last.seq + 1 if last else 0,
            at=self._now(),
            kind=kind,
            ticket_id=mask_text(ticket_id),
            payload={mask_text(key): mask_json(value) for key, value in payload.items()},
            prev_hash=last.hash if last else GENESIS,
            hash=GENESIS,
        )
        record = draft.model_copy(update={"hash": draft.computed_hash()})
        data = record.line() + b"\n"
        _parse(data)  # never write a record that verification would later reject
        try:
            _write_all(fd, data)
            os.fsync(fd)
        except OSError:
            with suppress(OSError):
                os.ftruncate(fd, size)
            raise
        return record


def verify(path: Path, *, expected_head: str | None = None) -> Verification:
    """Check every record and link. Pass a head hash stored elsewhere to detect truncation."""
    count, head = 0, GENESIS

    def bad(problem: str) -> Verification:
        return Verification(ok=False, records=count, head=head, problem=problem)

    try:
        with path.open("rb") as file:
            for number, line in enumerate(file, start=1):
                try:
                    record = _parse(line)
                except AuditError as error:
                    return bad(f"line {number}: {error}")
                if record.seq != count or record.prev_hash != head:
                    return bad(f"line {number}: does not follow the previous record")
                count, head = count + 1, record.hash
    except OSError as error:
        return bad(f"cannot read log ({type(error).__name__})")
    if expected_head is not None and head != expected_head:
        return bad("last record does not match the expected head hash")
    return Verification(ok=True, records=count, head=head)


def _canonical(value: object) -> bytes:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return text.encode("ascii")


def _parse(line: bytes) -> AuditRecord:
    if not line.endswith(b"\n"):
        raise AuditError("incomplete record")
    try:
        record = AuditRecord.model_validate_json(line)
        # Byte comparison also catches duplicate keys and reformatting that parsing would hide.
        intact = record.line() + b"\n" == line and record.hash == record.computed_hash()
    except (ValidationError, ValueError):
        raise AuditError("not a valid audit record") from None
    if not intact:
        raise AuditError("content does not match its hash")
    return record


def _read_last(fd: int, size: int) -> AuditRecord | None:
    if size == 0:
        return None
    tail, start = b"", size
    while start > 0 and b"\n" not in tail[:-1]:
        step = min(_BLOCK, start)
        start -= step
        chunk = os.pread(fd, step, start)
        if len(chunk) != step:
            raise AuditError("log changed while it was being read")
        tail = chunk + tail
    return _parse(tail[tail[:-1].rfind(b"\n") + 1 :])


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]
