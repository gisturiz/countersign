"""Countersign's own record of every write it started.

Stripe can forget an idempotency key after 24 hours, so it can't be the only memory. A row is opened
before the request and closed once the result is known. While a row is open, the database allows no
other write on that charge.
"""

import fcntl
import hashlib
import os
import sqlite3
import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from countersign.domain.money import Money
from countersign.policy.engine import History, RefundAction

_SCHEMA = """
CREATE TABLE IF NOT EXISTS writes (
    action TEXT PRIMARY KEY,
    ticket TEXT NOT NULL,
    customer TEXT NOT NULL,
    charge TEXT NOT NULL,
    amount INTEGER NOT NULL,
    currency TEXT NOT NULL,
    started_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open', 'succeeded', 'rejected')),
    refund TEXT
) STRICT;
CREATE UNIQUE INDEX IF NOT EXISTS one_open_write_per_charge ON writes (charge) WHERE state = 'open';
"""


class LedgerError(Exception):
    """The ledger can't be used, or refused the entry. Nothing may be written to Stripe."""


class BusyError(LedgerError):
    """Another process is working on this customer."""


@contextmanager
def connect(path: Path) -> Generator[sqlite3.Connection]:
    """One short transaction. Hooks run on their own threads, so connections aren't shared."""
    try:
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute("PRAGMA synchronous = FULL")
            yield db
    except sqlite3.Error as error:
        raise LedgerError(f"ledger error ({type(error).__name__})") from error


class Ledger:
    def __init__(
        self, path: Path, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self.path = path
        self._now = now
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
        except OSError as error:
            raise LedgerError(f"cannot open ledger ({type(error).__name__})") from error
        with self._connection() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def lock(self, customer: str, wait_seconds: float = 10) -> Generator[None]:
        """Held from reading facts until the result is recorded.

        It covers the customer, not just the charge, because caps count across charges. The
        operating system releases it if the process dies.
        """
        folder = self.path.parent / "locks"
        name = hashlib.sha256(customer.encode()).hexdigest()
        try:
            folder.mkdir(mode=0o700, exist_ok=True)
            fd = os.open(folder / name, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as error:
            raise LedgerError(f"cannot open lock ({type(error).__name__})") from error
        try:
            deadline = time.monotonic() + wait_seconds
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise BusyError("customer is locked") from None
                    time.sleep(0.02)
            yield
        finally:
            os.close(fd)

    def open_writes(self, customer: str | None = None) -> list[tuple[RefundAction, datetime]]:
        """Writes with no recorded result, for one customer or all of them."""
        with self._connection() as db:
            rows = db.execute(
                "SELECT action, ticket, customer, charge, amount, currency, started_at FROM writes"
                " WHERE state = 'open' AND (customer = ? OR ? IS NULL) ORDER BY started_at",
                (customer, customer),
            ).fetchall()
        found: list[tuple[RefundAction, datetime]] = []
        for digest, ticket, who, charge, amount, currency, at in rows:
            action = RefundAction(ticket, who, charge, Money(amount=amount, currency=currency))
            if action.digest != digest:
                raise LedgerError("a ledger entry was altered")
            found.append((action, datetime.fromisoformat(at)))
        return found

    def state(self, action: RefundAction) -> tuple[str, str | None] | None:
        """(state, refund ID) of this action, or None if it was never started."""
        with self._connection() as db:
            return db.execute(
                "SELECT state, refund FROM writes WHERE action = ?", (action.digest,)
            ).fetchone()

    def history(self, action: RefundAction) -> History:
        with self._connection() as db:
            by_ticket = db.execute(
                "SELECT count(*) FROM writes WHERE ticket = ? AND state != 'rejected'",
                (action.ticket_id,),
            ).fetchone()
            by_customer = db.execute(
                "SELECT started_at FROM writes WHERE customer = ? AND state != 'rejected'",
                (action.requester,),
            ).fetchall()
            repeated = db.execute("SELECT 1 FROM writes WHERE action = ?", (action.digest,))
            is_repeated = repeated.fetchone() is not None
            open_row = db.execute(
                "SELECT 1 FROM writes WHERE charge = ? AND state = 'open'", (action.charge_id,)
            )
            is_open = open_row.fetchone() is not None
        return History(
            ticket_writes=by_ticket[0],
            customer_writes=tuple(datetime.fromisoformat(at) for (at,) in by_customer),
            repeated=is_repeated,
            unresolved=is_open,
        )

    def begin(self, action: RefundAction) -> None:
        with self._connection() as db:
            db.execute(
                "INSERT INTO writes VALUES (?, ?, ?, ?, ?, ?, ?, 'open', NULL)",
                (
                    action.digest,
                    action.ticket_id,
                    action.requester,
                    action.charge_id,
                    action.amount.amount,
                    action.amount.currency,
                    self._now().isoformat(),
                ),
            )

    def finish(
        self,
        action: RefundAction,
        state: Literal["succeeded", "rejected"],
        refund_id: str | None = None,
    ) -> None:
        with self._connection() as db:
            changed = db.execute(
                "UPDATE writes SET state = ?, refund = ? WHERE action = ? AND state = 'open'",
                (state, refund_id, action.digest),
            ).rowcount
            if changed != 1:
                raise LedgerError("no open entry for this action")

    def _connection(self) -> AbstractContextManager[sqlite3.Connection]:
        return connect(self.path)
