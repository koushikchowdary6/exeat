"""Run the public walkthrough and verify the operator sees the finance scenario in order."""

import subprocess
import sys

result = subprocess.run(
    [sys.executable, "examples/openai_finance.py", "--restart-demo"],
    stdout=subprocess.PIPE,
    text=True,
    timeout=90,
)
print(result.stdout, end="", flush=True)
result.check_returncode()
lines = iter(result.stdout.splitlines())
for required in (
    ("pay-900-hold:", "$900.00 on ledger.transfer", "Transfers above $700 need a person"),
    ("Queued: finance-assistant ledger.transfer 900",),
    ("Restarted board: same ticket, arguments, reason and fingerprint",),
    ("Allowed:", "$900.00", "Today $1,680.00 of $2,500.00"),
    ("Denied:", "$900.00", "$2,580.00, over the daily ceiling of $2,500.00"),
    ("audit: backend.unauthorized ledger.transfer 900 tool_ran=False",),
    ("audit: queue.restored ledger.transfer 900 tool_ran=False",),
):
    if not any(all(fragment in line for fragment in required) for line in lines):
        raise SystemExit(f"Missing or out-of-order demo output: {required!r}")
