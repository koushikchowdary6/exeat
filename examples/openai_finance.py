"""Run the finance payment scenario through an SDK FunctionTool and open its board."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from exeat.dashboard.server import Board, make_server
from exeat.demo.backend import FinanceBackend
from exeat.demo.scenario import payment_steps
from exeat.errors import ToolError
from exeat.locate import finance_example_dir


async def queue_payment(board):
    try:
        from agents import function_tool
        from agents.tool_context import ToolContext
    except ModuleNotFoundError as exc:
        if exc.name == "agents":
            raise SystemExit("Install the SDK with: python -m pip install openai-agents==0.26.2") from exc
        raise

    @function_tool(failure_error_function=None)
    def ledger_transfer(amount_usd: int, vendor_id: str, memo: str) -> str:
        """Request a payment as the finance assistant."""
        result = board.run_call(
            "finance-assistant",
            "ledger.transfer",
            {
                "amount_usd": amount_usd,
                "vendor_id": vendor_id,
                "memo": memo,
            },
        )
        return json.dumps(result)

    # Seed the ledger with the same two payments as the CLI demo, then request $900.
    transfer = payment_steps()[2]
    try:
        FinanceBackend(board.sandbox).call(transfer.tool, transfer.arguments)
    except ToolError as exc:
        print(f"Direct $900 transfer: {exc}", flush=True)
    else:
        raise RuntimeError("Direct transfer unexpectedly executed")

    for step in payment_steps()[:3]:
        arguments = json.dumps(step.arguments)
        context = ToolContext(
            context=None, tool_name=ledger_transfer.name, tool_call_id=step.id, tool_arguments=arguments
        )
        result = json.loads(await ledger_transfer.on_invoke_tool(context, arguments))
        print(f"{step.id}: {result['reason']}", flush=True)
        if result["effect"] != step.expect.value:
            raise RuntimeError(f"Unexpected finance demo result: {result['effect']}")


def main():
    root = finance_example_dir()
    with TemporaryDirectory(prefix="exeat-sdk-") as directory:
        state = Path(directory)
        board = Board(
            policy_path=root / "agent-policy.yaml",
            manifest_path=root / "tool-manifest.yaml",
            audit_path=state / "audit.jsonl",
            approval_path=state / "approvals.jsonl",
            sandbox=root,
        )
        with make_server(board, port=4747) as server:
            asyncio.run(queue_payment(board))
            print("Approval queue: http://127.0.0.1:4747", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
