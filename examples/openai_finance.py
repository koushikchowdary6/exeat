"""Run the finance payment scenario through an SDK FunctionTool and open its board."""

import argparse
import asyncio
import json
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import Request, urlopen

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
    for step in payment_steps()[:3]:
        arguments = json.dumps(step.arguments)
        context = ToolContext(
            context=None, tool_name=ledger_transfer.name, tool_call_id=step.id, tool_arguments=arguments
        )
        result = json.loads(await ledger_transfer.on_invoke_tool(context, arguments))
        print(f"{step.id}: {result['reason']}", flush=True)
        if result["effect"] != step.expect.value:
            raise RuntimeError(f"Unexpected finance demo result: {result['effect']}")


def refused_direct_call(board):
    transfer = payment_steps()[2]
    try:
        FinanceBackend(board.sandbox, board.audit).call(transfer.tool, transfer.arguments)
    except ToolError as exc:
        print(f"Direct $900 transfer: {exc}", flush=True)
    else:
        raise RuntimeError("Direct transfer unexpectedly executed")


def open_board(state):
    root = finance_example_dir()
    return Board(
        policy_path=root / "agent-policy.yaml",
        manifest_path=root / "tool-manifest.yaml",
        audit_path=state / "audit.jsonl",
        approval_path=state / "approvals.jsonl",
        sandbox=root,
    )


def serve_stage(state, seed, pipe):
    board = open_board(state)
    with make_server(board) as server:
        if seed:
            asyncio.run(queue_payment(board))
            refused_direct_call(board)
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            pipe.send(server.server_port)
            pipe.recv()
        finally:
            server.shutdown()
            thread.join()


def restart_demo(state):
    ctx = get_context("spawn")
    for seed in (True, False):
        parent, child = ctx.Pipe()
        process = ctx.Process(target=serve_stage, args=(state, seed, child))
        process.start()
        child.close()
        try:
            port = parent.recv()

            def api(path, payload=None):
                data = json.dumps(payload).encode() if payload is not None else None
                with urlopen(Request(f"http://127.0.0.1:{port}/api/{path}", data=data), timeout=10) as response:
                    return json.load(response)

            (row,) = api("snapshot")["held"]
            if seed:
                original = row
                print("Queued:", row["agent"], row["tool"], row["arguments"]["amount_usd"], flush=True)
            else:
                if row != original:
                    raise RuntimeError("Restored call differs from the held call")
                print("Restarted board: same ticket, arguments, reason and fingerprint")
                result = api("queue", {"id": row["id"], "action": "approve"})
                if result["effect"] != "allow" or api("snapshot")["held"]:
                    raise RuntimeError("Restored payment was not resolved")
                print(result["reason"])
                next_call = api("check", {key: row[key] for key in ("agent", "tool", "arguments")})
                if next_call["rule"] != "spend.per_day":
                    raise RuntimeError("Expected daily ceiling denial")
                print(next_call["reason"])
                for event in api("snapshot")["audit"]:
                    if event["rule"] in {"backend.unauthorized", "queue.restored"}:
                        print(
                            "audit:",
                            event["rule"],
                            event["tool"],
                            event["arguments"]["amount_usd"],
                            "tool_ran=" + str(event["tool_ran"]),
                        )
        finally:
            if process.is_alive():
                parent.send("stop")
            process.join()
            parent.close()
        if process.exitcode:
            raise RuntimeError("Board process failed")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--restart-demo", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="exeat-sdk-") as directory:
        state = Path(directory)
        if args.restart_demo:
            restart_demo(state)
            return
        board = open_board(state)
        with make_server(board, port=4747) as server:
            asyncio.run(queue_payment(board))
            refused_direct_call(board)
            print("Approval queue: http://127.0.0.1:4747", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
