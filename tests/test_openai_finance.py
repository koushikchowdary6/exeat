# SPDX-License-Identifier: MIT
import asyncio
import importlib
import os
import runpy
from pathlib import Path

import pytest

from exeat.dashboard.server import Board
from exeat.demo.scenario import payment_steps
from exeat.locate import finance_example_dir


def test_real_sdk_transfer_enters_board_queue(tmp_path):
    if os.environ.get("EXEAT_REQUIRE_AGENTS") == "1":
        importlib.import_module("agents")
    else:
        pytest.importorskip("agents")
    root = finance_example_dir()
    example = runpy.run_path(str(Path(__file__).resolve().parents[1] / "examples/openai_finance.py"))
    board = Board(
        policy_path=root / "agent-policy.yaml",
        manifest_path=root / "tool-manifest.yaml",
        audit_path=tmp_path / "audit",
        approval_path=tmp_path / "approvals",
        sandbox=root,
    )
    asyncio.run(example["queue_payment"](board))
    (held,) = board.snapshot()["held"]
    transfer = payment_steps()[2]
    assert held["arguments"] == transfer.arguments
    assert board.resolve(held["id"], "approve")["spend_cents"] == 90000
    assert board.snapshot()["held"] == []
    assert board.run_call(transfer.agent, transfer.tool, transfer.arguments)["rule"] == "spend.per_day"
