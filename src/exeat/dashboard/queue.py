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
            db.execute("CREATE TABLE IF NOT EXISTS tickets (id TEXT PRIMARY KEY, call TEXT, action TEXT)")

    def pending(self) -> list[dict[str, Any]]:
        with closing(sqlite3.connect(self.path)) as db:
            return [
                simplejson.loads(row[0], use_decimal=True)
                for row in db.execute("SELECT call FROM tickets WHERE action IS NULL ORDER BY rowid")
            ]

    def add(self, call: dict[str, Any]) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO tickets VALUES (?, ?, NULL)", (call["id"], simplejson.dumps(call)))

    def claim(self, ticket: str, action: str) -> tuple[dict[str, Any], str | None] | None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT call, action FROM tickets WHERE id=?", (ticket,)).fetchone()
            if row is None:
                return None
            if row[1] is None:
                db.execute("UPDATE tickets SET action=? WHERE id=?", (action, ticket))
            return simplejson.loads(row[0], use_decimal=True), row[1]
