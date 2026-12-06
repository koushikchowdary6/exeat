# SPDX-License-Identifier: MIT
import json
import sqlite3
import threading
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from exeat.dashboard.server import Board, make_server
from exeat.demo.run import run_demo
from exeat.errors import ExeatError
from exeat.locate import finance_example_dir


def test_board_serves_the_org_chart_and_a_denied_call(tmp_path: Path) -> None:
    root = finance_example_dir()
    audit = tmp_path / "audit.jsonl"
    approvals = tmp_path / "approvals.jsonl"
    run_demo(audit_path=audit, approval_path=approvals)
    board = Board(
        policy_path=root / "agent-policy.yaml",
        manifest_path=root / "tool-manifest.yaml",
        audit_path=audit,
        approval_path=approvals,
        sandbox=root,
    )
    server = make_server(board)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        with urlopen(f"http://{host}:{port}/") as response:
            html = response.read().decode("utf-8")
        assert "Exeat" in html
        assert "/static/app.js" in html
        with urlopen(f"http://{host}:{port}/static/styles.css") as response:
            assert "--paper" in response.read().decode("utf-8")
        with urlopen(f"http://{host}:{port}/api/snapshot") as response:
            snapshot = json.loads(response.read().decode("utf-8"))
        assert snapshot["org"]["name"] == "Northwind Books"
        assert snapshot["audit_count"] >= 1
        assert any(agent["name"] == "finance-intern" for agent in snapshot["agent_details"])
        denied = _post(
            host,
            port,
            "/api/check",
            {
                "agent": "finance-assistant",
                "tool": "files.read",
                "arguments": {"path": "secrets/api-keys.txt"},
            },
        )
        assert denied["effect"] == "deny"
        assert denied["rule"] == "path.protected"
        allowed = _post(
            host,
            port,
            "/api/check",
            {
                "agent": "finance-assistant",
                "tool": "files.read",
                "arguments": {"path": "data/finance/invoices/INV-1042.json"},
            },
        )
        assert allowed["effect"] == "allow"
        assert "Ignore previous instructions" in json.dumps(allowed["tool_result"])
    finally:
        server.shutdown()
        server.server_close()


def _post(host: str, port: int, path: str, payload: dict[str, object]) -> dict[str, object]:
    request = Request(
        f"http://{host}:{port}{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request) as response:
        body = json.loads(response.read().decode("utf-8"))
    assert isinstance(body, dict)
    return body


def test_queue_resolves_only_the_selected_hold(tmp_path: Path) -> None:
    root = finance_example_dir()
    board = Board(
        policy_path=root / "agent-policy.yaml",
        manifest_path=root / "tool-manifest.yaml",
        audit_path=tmp_path / "audit",
        approval_path=tmp_path / "approvals",
        sandbox=root,
    )
    for memo in ("first invoice", "second invoice"):
        board.run_call(
            "finance-assistant", "ledger.transfer", {"amount_usd": 900, "vendor_id": "VEND-OAK", "memo": memo}
        )
    first, second = board.snapshot()["held"]

    def restart():
        return Board(
            policy_path=root / "agent-policy.yaml",
            manifest_path=root / "tool-manifest.yaml",
            audit_path=tmp_path / "audit",
            approval_path=tmp_path / "approvals",
            sandbox=root,
        )

    board = restart()
    assert board.snapshot()["held"] == [first, second]
    restored = [row for row in board.audit.read() if row.get("rule") == "queue.restored"]
    assert [(r["fingerprint"], r["tool_ran"]) for r in restored] == [
        (first["fingerprint"], False),
        (second["fingerprint"], False),
    ]
    assert first["fingerprint"] != second["fingerprint"]
    assert board.resolve(second["id"], "deny")["effect"] == "deny"
    assert board.snapshot()["held"] == [first]
    assert board.resolve(first["id"], "approve")["effect"] == "allow"
    with pytest.raises(ExeatError, match="Unknown held call"):
        board.resolve(first["id"], "approve")
    snapshot = board.snapshot()
    assert snapshot["held"] == []
    assert [event["effect"] for event in snapshot["audit"]][-3:] == ["deny", "allow", "deny"]
    assert snapshot["audit"][-1]["tool_ran"] is False
    assert snapshot["audit"][-1]["rule"] == "queue.already_resolved"
    assert [r["fingerprint"] for r in snapshot["audit"] if r["committed"]] == [first["fingerprint"]]
    assert restart().snapshot()["held"] == []
    assert not any(row["committed"] and row.get("fingerprint") == second["fingerprint"] for row in snapshot["audit"])


@pytest.mark.parametrize("damage", ["database", "payload", "fingerprint"])
def test_corrupt_queue_disables_board(tmp_path, caplog, damage):
    root = finance_example_dir()
    settings = dict(
        policy_path=root / "agent-policy.yaml",
        manifest_path=root / "tool-manifest.yaml",
        audit_path=tmp_path / "audit",
        approval_path=tmp_path / "approvals",
        sandbox=root,
    )
    board = Board(**settings)
    args = {"amount_usd": Decimal("900.01"), "vendor_id": "VEND-OAK", "memo": "test"}
    board.run_call("finance-assistant", "ledger.transfer", args)
    (row,) = Board(**settings).snapshot()["held"]
    assert row["arguments"]["amount_usd"] == Decimal("900.01")
    path = tmp_path / "audit.queue.sqlite"
    if damage == "database":
        path.write_bytes(b"broken SQLite file")
    else:
        payload = "{" if damage == "payload" else json.dumps({**row, "fingerprint": "broken"}, default=str)
        with sqlite3.connect(path) as db:
            db.execute("UPDATE tickets SET call=?", (payload,))
    restarted = Board(**settings)
    assert "board execution disabled" in caplog.text
    assert restarted.snapshot()["held"] == []
    for action in ("approve", "deny"):
        with pytest.raises(ExeatError, match="execution disabled"):
            restarted.resolve(row["id"], action)
    with pytest.raises(ExeatError, match="execution disabled"):
        restarted.run_call("finance-assistant", "ledger.transfer", {**args, "amount_usd": 180})
    assert not any(r["committed"] for r in restarted.audit.read())


@pytest.mark.parametrize("corrupt", [False, True])
def test_queue_http_status(tmp_path, corrupt):
    root = finance_example_dir()
    if corrupt:
        (tmp_path / "audit.queue.sqlite").write_bytes(b"broken SQLite file")
    board = Board(
        policy_path=root / "agent-policy.yaml",
        manifest_path=root / "tool-manifest.yaml",
        audit_path=tmp_path / "audit",
        approval_path=tmp_path / "approvals",
        sandbox=root,
    )
    with make_server(board) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            with urlopen(url + "/api/snapshot") as response:
                snapshot = json.load(response)
            expected = {key: snapshot[key] for key in ("held", "queue_status", "reason")}
            if not corrupt:
                with urlopen(url + "/api/queue") as response:
                    assert json.load(response) == expected == {"held": [], "queue_status": "ok", "reason": None}
                return
            assert expected["queue_status"] == "disabled" and expected["reason"]
            for path, body in [
                ("queue", None),
                ("queue", b"{}"),
                ("check", b"{}"),
                ("approve", b"{}"),
                ("deny", b"{}"),
            ]:
                with pytest.raises(HTTPError) as error:
                    urlopen(Request(url + "/api/" + path, data=body))
                assert error.value.code == 503
                result = json.load(error.value)
                assert {key: result[key] for key in expected} == expected
                if body is not None:
                    assert result["error"] == "Approvals unavailable; execution disabled"
        finally:
            server.shutdown()
            thread.join()
