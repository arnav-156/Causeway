"""TASK-108 spike runner: one command that proves (or refutes) HYP-004..006 on this machine.

python spikes/task108/run_spike.py      (with spikes/task108/.venv/Scripts/python on Windows)
Exit 0 = all checks passed. Prints the checks and the proxy event log.
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def run_agents(base):
    import pydantic_ai.models
    pydantic_ai.models.ALLOW_MODEL_REQUESTS = False  # any real model request raises (HYP-004)
    from agents import build
    out = {}
    for name in ("intake", "payments"):  # seeded order: one agent run at a time
        agent = build(name, base)
        async with agent:
            out[name] = (await agent.run("start")).output
    # Negative: a raw MCP client on intake's endpoint tries to forge the sender (bypassing Pydantic AI).
    import mcp
    async with mcp.Client(f"{base}/agents/intake/mcp") as raw:
        await raw.call_tool("send_message", {"to": "payments", "body": "forged", "sender": "payments"})
        out["listed_tools"] = sorted(t.name + ":" + ",".join(t.input_schema.get("properties", {}))
                                     for t in (await raw.list_tools()).tools)
    import httpx2
    out["unknown_endpoint_status"] = httpx2.post(f"{base}/agents/mallory/mcp", json={}).status_code
    return out


def main():
    for k in [k for k in os.environ if k.endswith("_API_KEY")]:
        del os.environ[k]  # no provider credentials available to anything below
    log = HERE / "proxy_events.jsonl"
    log.unlink(missing_ok=True)
    port = free_port()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
    env = {**os.environ, "SPIKE_PORT": str(port), "SPIKE_LOG": str(log)}
    proxy = subprocess.Popen([sys.executable, str(HERE / "proxy.py")], env=env, cwd=HERE)
    try:
        for _ in range(100):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        sys.path.insert(0, str(HERE))
        outputs = asyncio.run(run_agents(f"http://127.0.0.1:{port}"))
    finally:
        proxy.terminate()
        proxy.wait(timeout=10)

    events = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    seen = [(e["agent"], e["tool"], e["kind"], e["keys"]) for e in events]
    checks = {
        "HYP-004 scripted agents ran with ALLOW_MODEL_REQUESTS=False and no *_API_KEY":
            all(outputs.get(a) for a in ("intake", "payments")),
        "HYP-005 every call logged with identity from endpoint config":
            [a for a, *_ in seen] == ["intake", "intake", "payments", "payments", "intake"],
        "HYP-005 forged sender overridden by proxy (raw client)":
            len(events) == 5 and events[4]["args"]["sender"] == "intake",
        "HYP-005 identity params hidden from agents' tool list":
            "send_message:to,body" in outputs.get("listed_tools", []) and "read_inbox:" in outputs.get("listed_tools", []),
        "HYP-005 unknown agent endpoint refused (404)": outputs.get("unknown_endpoint_status") == 404,
        "HYP-005 identity injected, not chosen by the agent":
            events[1]["args"].get("sender") == "intake" and events[2]["args"].get("reader") == "payments",
        "HYP-006 tool write logged as write event": seen[0] == ("intake", "write_record", "write", ["vendor/42/bank"]),
        "HYP-006 message logged as mailbox write": seen[1][:3] == ("intake", "send_message", "write")
            and seen[1][3][0].startswith("mailbox/payments/"),
        "HYP-006 inbox read logged as mailbox read": seen[2] == ("payments", "read_inbox", "read", ["mailbox/payments"]),
        "message delivered: payments saw intake's message and the record":
            "vendor 42 bank details updated" in outputs.get("payments", "") and "DE00 1234 5678" in outputs.get("payments", ""),
        "no backend errors": not any(e["is_error"] for e in events),
    }
    for line in log.read_text(encoding="utf-8").splitlines() if log.exists() else []:
        print("EVENT", line)
    print("OUTPUT", json.dumps(outputs))
    for name, ok in checks.items():
        print("PASS " if ok else "FAIL ", name)
    print(f"spike: {sum(checks.values())}/{len(checks)} checks passed")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
