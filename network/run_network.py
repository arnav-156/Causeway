"""Run the reference network behind the Causeway gateway, in seeded rounds (TASK-102).

    network/.venv/Scripts/python network/run_network.py --gateway-python .venv/Scripts/python --workdir DIR

Starts the gateway (in its own venv) with network/config.json, then runs the four agents one at a time in a
fixed order for --rounds rounds; --plan says which documents intake processes in which round. Prints a JSON summary of agent
outputs. The provenance log and state end up in DIR for inspection.

Live mode (TASK-312): --model deepseek:deepseek-chat runs the agents on a real LLM (key from DEEPSEEK_API_KEY in
the environment). Keys are removed before the gateway starts and given back only to the agents; each agent turn
is capped at --request-limit model requests. Fault turns stay scripted. Without --model no model call is possible.
"""
import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from http.client import HTTPException
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_ready(base, agents, gw, timeout):
    """Block until every per-agent endpoint {base}/agents/<a>/mcp is served by the gateway's MCP session manager.

    A bare TCP accept is not enough (and a timeout used to fall through silently, so agents started against a
    gateway that was not up yet). The probe carries an unknown session id: a running manager answers it with a
    JSON 404 and opens no session; the app's own text 404 means that agent has no endpoint. Raises RuntimeError
    naming the endpoints still down after `timeout` seconds, or at once if the gateway process exits.
    """
    pending, deadline = list(agents), time.monotonic() + timeout
    while True:
        for a in list(pending):
            req = urllib.request.Request(f"{base}/agents/{a}/mcp", headers={"mcp-session-id": "readiness-probe"})
            try:
                urllib.request.urlopen(req, timeout=2).close()
                pending.remove(a)
            except urllib.error.HTTPError as e:
                if e.headers.get_content_type() == "application/json":
                    pending.remove(a)
            except (OSError, HTTPException):  # refused, reset, or not speaking HTTP yet
                pass
        if not pending:
            return
        if gw.poll() is not None:
            raise RuntimeError(f"gateway exited with {gw.returncode} before its endpoints came up")
        if time.monotonic() > deadline:
            raise RuntimeError(f"gateway endpoints not ready after {timeout}s: {', '.join(pending)}")
        time.sleep(0.2)


def unreachable_start(out):
    """True when every round-1 turn failed to reach the gateway: the run never happened and must not be scored."""
    first = [o for o in out if o["round"] == 1]
    return bool(first) and all("failed to connect" in o.get("error", "") for o in first)


def parse_plan(text):
    """'1:INV-7,INV-9;2:INV-8' -> {1: ['INV-7', 'INV-9'], 2: ['INV-8']}"""
    plan = {}
    for part in filter(None, text.split(";")):
        r, docs = part.split(":")
        plan[int(r)] = [d for d in docs.split(",") if d]
    return plan


async def rounds(base, n, plan, scripts=(), model=None, request_limit=12):
    import pydantic_ai.models
    from pydantic_ai.usage import UsageLimits
    pydantic_ai.models.ALLOW_MODEL_REQUESTS = model is not None  # scripted: any real model call raises
    sys.path.insert(0, str(HERE))
    from agents import AGENTS, build
    out = []
    for r in range(1, max([n, *plan]) + 1):
        turns = [("intake", f"process document {d}") for d in plan.get(r, [])] or [("intake", "tick")]
        turns += [(name, "tick") for name in AGENTS if name != "intake"]
        for s in scripts:  # fault drills: a misbehaving turn right before that agent's normal turn
            if s["round"] == r:
                at = next(i for i, (n_, _) in enumerate(turns) if n_ == s["agent"])
                turns.insert(at, (s["agent"], s["calls"]))
        for name, prompt in turns:  # seeded, fixed order: one agent at a time
            calls = prompt if isinstance(prompt, list) else None
            prompt = "scripted fault turn" if calls is not None else prompt
            agent = build(name, f"{base}/agents/{name}/mcp", model=model, calls=calls)
            try:
                async with agent:
                    out.append({"round": r, "agent": name, "prompt": prompt, "output": (await agent.run(prompt, usage_limits=UsageLimits(request_limit=request_limit))).output})
            except Exception as ex:  # one agent's turn failing (e.g. its calls refused) must not stop the network
                out.append({"round": r, "agent": name, "prompt": prompt, "error": f"{type(ex).__name__}: {ex}"[:300]})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway-python", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--scripts", help="JSON list of {round, agent, calls} scripted fault turns")
    ap.add_argument("--plan", default="1:INV-7", help="documents for intake per round, e.g. '1:INV-7,INV-9;2:INV-8'")
    ap.add_argument("--ready-timeout", type=float, default=60, help="seconds to wait for every agent endpoint")
    ap.add_argument("--model", help="live mode: Pydantic AI model name, e.g. deepseek:deepseek-chat (default: scripted)")
    ap.add_argument("--request-limit", type=int, default=12, help="live mode: max model requests per agent turn")
    a = ap.parse_args(argv)
    keys = {k: os.environ.pop(k) for k in [k for k in os.environ if k.endswith("_API_KEY")]}  # never in the gateway
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
    port = free_port()
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    gpy = Path(a.gateway_python).absolute()  # not resolve(): a venv python is a symlink on Linux; resolving it leaves the venv
    if not gpy.exists() and gpy.with_suffix(".exe").exists():  # Windows venv interpreter
        gpy = gpy.with_suffix(".exe")
    gw = subprocess.Popen([str(gpy), "-m", "causeway.serve", str(Path(a.config).resolve()),
                           "--workdir", a.workdir, "--port", str(port)], env=env, cwd=ROOT)
    try:
        agents = json.loads(Path(a.config).read_text(encoding="utf-8"))["agents"]
        wait_ready(f"http://127.0.0.1:{port}", agents, gw, a.ready_timeout)
        scripts = json.loads(Path(a.scripts).read_text(encoding="utf-8")) if a.scripts else []
        if a.model:
            os.environ.update(keys)  # agents only; the gateway process was started without them
        out = asyncio.run(rounds(f"http://127.0.0.1:{port}", a.rounds, parse_plan(a.plan), scripts, a.model, a.request_limit))
    finally:
        gw.terminate()
        gw.wait(timeout=15)
    print(json.dumps(out))
    if unreachable_start(out):
        print("run failed: every round-1 turn failed to connect to the gateway", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
