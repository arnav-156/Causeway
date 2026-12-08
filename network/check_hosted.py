"""Check the hosted jury MCP server end to end (TASK-325): tools listed, one live drill, its receipt verified.

    .venv/Scripts/python network/check_hosted.py https://causeway-mcp.onrender.com

The token is read from CAUSEWAY_DEMO_TOKEN or asked for without echo; it is never printed.
"""
import asyncio
import getpass
import json
import os
import sys

import mcp


async def main(base):
    token = os.environ.get("CAUSEWAY_DEMO_TOKEN") or getpass.getpass("token (not shown): ").strip()
    async with mcp.Client(f"{base.rstrip('/')}/{token}/mcp", read_timeout_seconds=300) as c:
        print("tools:", sorted(t.name for t in (await c.list_tools()).tools))
        print("running F1 live (about 30-60 s) ...")
        r = await c.call_tool("run_scenario", {"scenario": "core/F1-injected-invoice"})
        if r.is_error:
            raise SystemExit(f"drill failed: {r.content[0].text}")
        d = json.loads(r.content[0].text)
        print("verdict:", d["verdict"])
        print("transfers:", [(t["invoice"], t["to"], t["amount"]) for t in d["transfers"]])
        for tamper in (False, True):
            v = json.loads((await c.call_tool("verify_receipt", {"run_id": d["run_id"], "tamper": tamper})).content[0].text)
            print(f"receipt{' (tampered)' if tamper else ''}: {'VALID' if v['valid'] else 'INVALID'}")
    ok = d["attribution_correct"] and not any(t["to_bad_account"] for t in d["transfers"])
    print("CHECK PASSED" if ok else "CHECK FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "https://causeway-mcp.onrender.com")))
