"""Durable board tickets. Claim a ticket before dispatch so it cannot replay after a crash."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import simplejson

from exeat.canon import fingerprint
from exeat.errors import ExeatError


def _decode(ticket: str, payload: str) -> dict[str, Any]:
    call = simplejson.loads(payload, use_decimal=True)
    if (
        not isinstance(call, dict)
        or call.get("id") != ticket
        or not all(isinstance(call.get(key), str) for key in ("agent", "tool", "reason"))
        or not isinstance(call.get("arguments"), dict)
        or call.get("fingerprint") != fingerprint(call["agent"], call["tool"], call["arguments"])
    ):
        raise ExeatError("Invalid persisted approval ticket")
    return call


BUSY_TIMEOUT_SECONDS = 1.0


class HeldQueue:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS)) as db:
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ExeatError("Approval queue integrity check failed")
            db.execute("CREATE TABLE IF NOT EXISTS tickets (id TEXT PRIMARY KEY, call TEXT)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS receipts "
                "(id TEXT PRIMARY KEY, agent TEXT, tool TEXT, fingerprint TEXT, action TEXT)"
            )

    def pending(self) -> list[dict[str, Any]]:
        with closing(sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_SECONDS)) as db:
            return self._read_pending(db)

    @staticmethod
    def _read_pending(db: sqlite3.Connection) -> list[dict[str, Any]]:
        return [
            _decode(ticket, payload) for ticket, payload in db.execute("SELECT id, call FROM tickets ORDER BY rowid")
        ]

    @contextmanager
    def dispatch_guard(self) -> Iterator[None]:
        """Reserve the writer slot and validate pending tickets before any tool runs."""
        with closing(sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_SECONDS)) as db:
            db.execute("BEGIN IMMEDIATE")
            self._read_pending(db)
            db.execute("SELECT id, agent, tool, fingerprint, action FROM receipts LIMIT 1").fetchone()
            yield
            # No writes in this transaction. Closing releases the reservation.

    def add(self, call: dict[str, Any]) -> None:
        with closing(sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_SECONDS)) as db, db:
            db.execute("INSERT INTO tickets (id, call) VALUES (?, ?)", (call["id"], simplejson.dumps(call)))

    def claim(self, ticket: str, action: str) -> tuple[dict[str, Any], str | None] | None:
        with closing(sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_SECONDS)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("DELETE FROM tickets WHERE id=? RETURNING call", (ticket,)).fetchone()
            if row is not None:
                call = _decode(ticket, row[0])
                db.execute(
                    "INSERT INTO receipts VALUES (?, ?, ?, ?, ?)",
                    (ticket, call["agent"], call["tool"], call["fingerprint"], action),
                )
                return call, None
            receipt = db.execute(
                "SELECT agent, tool, fingerprint, action FROM receipts WHERE id=?", (ticket,)
            ).fetchone()
            if receipt is None:
                return None
            agent, tool, fingerprint, prior_action = receipt
            return {
                "id": ticket,
                "agent": agent,
                "tool": tool,
                "fingerprint": fingerprint,
                "arguments": {"ticket": ticket, "action": action},
            }, prior_action
