"""Countersign's own record of every write it started.

Stripe can forget an idempotency key after 24 hours, so it can't be the only memory. A row is opened
before the request and closed once the result is known. While a row is open, the database allows no
other write on that charge.
"""

import os
import sqlite3
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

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


class Ledger:
    def __init__(
        self, path: Path, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._path = path
        self._now = now
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
        except OSError as error:
            raise LedgerError(f"cannot open ledger ({type(error).__name__})") from error
        with self._connection() as db:
            db.executescript(_SCHEMA)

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

    @contextmanager
    def _connection(self) -> Generator[sqlite3.Connection]:
        """One short transaction. Hooks run on their own threads, so connections aren't shared."""
        try:
            with closing(sqlite3.connect(self._path, timeout=5)) as db, db:
                db.execute("PRAGMA synchronous = FULL")
                yield db
        except sqlite3.Error as error:
            raise LedgerError(f"ledger error ({type(error).__name__})") from error
