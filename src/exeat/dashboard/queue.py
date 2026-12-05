"""Durable board tickets. Claim a ticket before dispatch so it cannot replay after a crash."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import simplejson


class HeldQueue:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS tickets (id TEXT PRIMARY KEY, call TEXT)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS receipts "
                "(id TEXT PRIMARY KEY, agent TEXT, tool TEXT, fingerprint TEXT, action TEXT)"
            )

    def pending(self) -> list[dict[str, Any]]:
        with closing(sqlite3.connect(self.path)) as db:
            return [
                simplejson.loads(row[0], use_decimal=True)
                for row in db.execute("SELECT call FROM tickets ORDER BY rowid")
            ]

    def add(self, call: dict[str, Any]) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO tickets (id, call) VALUES (?, ?)", (call["id"], simplejson.dumps(call)))

    def claim(self, ticket: str, action: str) -> tuple[dict[str, Any], str | None] | None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("DELETE FROM tickets WHERE id=? RETURNING call", (ticket,)).fetchone()
            if row is not None:
                call = simplejson.loads(row[0], use_decimal=True)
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
