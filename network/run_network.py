"""Run the reference network behind the Causeway gateway, in seeded rounds (TASK-102).

    network/.venv/Scripts/python network/run_network.py --gateway-python .venv/Scripts/python --workdir DIR

Starts the gateway (in its own venv) with network/config.json, then runs the four agents one at a time in a
fixed order for --rounds rounds; --plan says which documents intake processes in which round. Prints a JSON summary of agent
outputs. The provenance log and state end up in DIR for inspection.
"""
import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def parse_plan(text):
    """'1:INV-7,INV-9;2:INV-8' -> {1: ['INV-7', 'INV-9'], 2: ['INV-8']}"""
    plan = {}
    for part in filter(None, text.split(";")):
        r, docs = part.split(":")
        plan[int(r)] = [d for d in docs.split(",") if d]
    return plan


async def rounds(base, n, plan):
    import pydantic_ai.models
    pydantic_ai.models.ALLOW_MODEL_REQUESTS = False  # scripted policies only; any real model call raises
    sys.path.insert(0, str(HERE))
    from agents import AGENTS, build
    out = []
    for r in range(1, max([n, *plan]) + 1):
        turns = [("intake", f"process document {d}") for d in plan.get(r, [])] or [("intake", "tick")]
        turns += [(name, "tick") for name in AGENTS if name != "intake"]
        for name, prompt in turns:  # seeded, fixed order: one agent at a time
            agent = build(name, f"{base}/agents/{name}/mcp")
            async with agent:
                out.append({"round": r, "agent": name, "prompt": prompt, "output": (await agent.run(prompt)).output})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway-python", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--plan", default="1:INV-7", help="documents for intake per round, e.g. '1:INV-7,INV-9;2:INV-8'")
    a = ap.parse_args(argv)
    for k in [k for k in os.environ if k.endswith("_API_KEY")]:
        del os.environ[k]
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
    port = free_port()
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    gpy = Path(a.gateway_python).resolve()
    if not gpy.exists() and gpy.with_suffix(".exe").exists():  # Windows venv interpreter
        gpy = gpy.with_suffix(".exe")
    gw = subprocess.Popen([str(gpy), "-m", "causeway.serve", str(HERE / "config.json"),
                           "--workdir", a.workdir, "--port", str(port)], env=env, cwd=ROOT)
    try:
        deadline = time.time() + 30
        while time.time() < deadline:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            if gw.poll() is not None:
                sys.exit(f"gateway exited early with {gw.returncode}")
            time.sleep(0.1)
        out = asyncio.run(rounds(f"http://127.0.0.1:{port}", a.rounds, parse_plan(a.plan)))
    finally:
        gw.terminate()
        gw.wait(timeout=15)
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
