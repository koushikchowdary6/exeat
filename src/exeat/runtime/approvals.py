# SPDX-License-Identifier: MIT
"""Human approvals. Granting and consuming are both append-only events."""

from __future__ import annotations

import fcntl
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any

from exeat.canon import fingerprint
from exeat.jsonl import append_jsonl, read_jsonl
from exeat.runtime.clock import Clock, SystemClock, isoformat

DEFAULT_TTL_SECONDS = 30 * 60


class ApprovalLog:
    def __init__(self, path: Path, clock: Clock | None = None) -> None:
        self.path = path
        self.clock = clock or SystemClock()

    def read(self) -> list[dict[str, Any]]:
        return read_jsonl(self.path)

    def grant(
        self,
        *,
        agent: str,
        tool: str,
        arguments: dict[str, Any],
        by: str,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> dict[str, Any]:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        now = self.clock.now()
        record: dict[str, Any] = {
            "v": 1,
            "type": "approval",
            "id": f"apr_{secrets.token_hex(6)}",
            "ts": isoformat(now),
            "expires": isoformat(now + timedelta(seconds=ttl_seconds)),
            "agent": agent,
            "tool": tool,
            "fingerprint": fingerprint(agent, tool, arguments),
            "by": by,
        }
        append_jsonl(self.path, record)
        return record

    def deny(
        self,
        *,
        agent: str,
        tool: str,
        arguments: dict[str, Any],
        by: str,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> dict[str, Any]:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        now = self.clock.now()
        record: dict[str, Any] = {
            "v": 1,
            "type": "denial",
            "id": f"den_{secrets.token_hex(6)}",
            "ts": isoformat(now),
            "expires": isoformat(now + timedelta(seconds=ttl_seconds)),
            "agent": agent,
            "tool": tool,
            "fingerprint": fingerprint(agent, tool, arguments),
            "by": by,
        }
        append_jsonl(self.path, record)
        return record

    def consume(self, approval_id: str, *, audit_id: str) -> bool:
        # Independent Leash instances can both decide before either callback starts.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_name(self.path.name + ".claim.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if any(row.get("type") == "consumed" and row.get("approval_id") == approval_id for row in self.read()):
                return False
            self._record_consumption(approval_id, audit_id)
            return True

    def _record_consumption(self, approval_id: str, audit_id: str) -> None:
        append_jsonl(
            self.path,
            {
                "v": 1,
                "type": "consumed",
                "approval_id": approval_id,
                "audit_id": audit_id,
                "ts": isoformat(self.clock.now()),
            },
        )
