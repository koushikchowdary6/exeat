# SPDX-License-Identifier: MIT
import json
import sqlite3
import threading
from contextlib import closing
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from exeat.dashboard.server import Board, make_server
from exeat.errors import ExeatError
from exeat.locate import finance_example_dir


@pytest.mark.parametrize("failure", ["locked", "corrupt", "claim_decode", "after_claim", "pending", "add"])
def test_running_board_fails_closed(tmp_path, monkeypatch, caplog, failure):
    root = finance_example_dir()
    settings = dict(
        policy_path=root / "agent-policy.yaml",
        manifest_path=root / "tool-manifest.yaml",
        sandbox=root,
        audit_path=tmp_path / "audit",
        approval_path=tmp_path / "approvals",
    )
    board = Board(**settings)
    args = {"amount_usd": 900, "vendor_id": "VEND-OAK", "memo": "rush"}
    call = {"agent": "finance-assistant", "tool": "ledger.transfer", "arguments": args}
    board.run_call(**call)
    (row,) = board.queue_snapshot()["held"]
    queue = board.queue
    assert queue is not None
    path = queue.path
    with make_server(board) as server, closing(sqlite3.connect(path, check_same_thread=False)) as external:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/api/"
        try:
            with urlopen(url + "queue") as response:
                assert json.load(response)["queue_status"] == "ok"
            endpoint, payload = "check", {**call, "arguments": {**args, "amount_usd": 180}}
            if failure == "locked":
                external.execute("BEGIN IMMEDIATE")
            elif failure == "corrupt":
                path.write_bytes(b"broken SQLite file")
            elif failure == "pending":
                external.execute("UPDATE tickets SET call='{}'")
                external.commit()
                endpoint, payload = "queue", None
            elif failure == "add":
                external.execute(
                    "CREATE TRIGGER fail_insert BEFORE INSERT ON tickets BEGIN SELECT RAISE(ABORT,'insert failed'); END"
                )
                external.commit()
                payload = call
            else:
                endpoint, payload = "queue", {"id": row["id"], "action": "approve"}
                if failure == "claim_decode":
                    external.execute("UPDATE tickets SET call='{'")
                    external.commit()
                else:
                    claim = queue.claim

                    def claim_then_lock(ticket, action):
                        result = claim(ticket, action)
                        external.execute("BEGIN EXCLUSIVE")
                        return result

                    monkeypatch.setattr(queue, "claim", claim_then_lock)

            def no_execution(*args):
                pytest.fail("backend ran after a queue failure")

            monkeypatch.setattr("exeat.demo.backend.FinanceBackend.call", no_execution)
            body = json.dumps(payload).encode() if payload is not None else None
            with pytest.raises(HTTPError) as error:
                urlopen(Request(url + endpoint, data=body))
            assert error.value.code == 503
            assert json.load(error.value)["queue_status"] == "disabled"
            external.rollback()
            state = board.queue_snapshot()
            assert state["queue_status"] == "disabled" and state["held"] == [] and state["reason"]
            assert "Approval queue unavailable; board execution disabled" in caplog.text
            event = board.audit.read()[-1]
            assert event["rule"] == "queue.unavailable" and event["tool_ran"] is False
            assert not any(e["committed"] for e in board.audit.read())
            if failure in {"locked", "after_claim"}:
                assert "locked" in state["reason"]
                restarted = Board(**settings)
                assert restarted.queue_snapshot()["queue_status"] == "ok"
                if failure == "after_claim":
                    assert restarted.queue_snapshot()["held"] == []
                    assert not (tmp_path / "approvals").exists()
                    with pytest.raises(ExeatError, match="Unknown held call"):
                        restarted.resolve(row["id"], "approve")
            elif failure == "corrupt":
                assert Board(**settings).queue_snapshot()["queue_status"] == "disabled"
        finally:
            server.shutdown()
            thread.join()
