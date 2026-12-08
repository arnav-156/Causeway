"""Hosted demo for the jury (TASK-325): one MCP endpoint that runs Causeway drills live on the reference network.

    CAUSEWAY_DEMO_TOKEN=... python -m causeway.demo_server --host 0.0.0.0 --port 8000
    python -m causeway.demo_server --no-auth          (local testing only; binds 127.0.0.1)

Endpoint: /mcp with "Authorization: Bearer <token>", or /<token>/mcp for clients that take only a URL.
GET /health is open, for the host's health check.

Each drill is a real run of network/faults.py (gateway, tool servers and four scripted agents as subprocesses),
scored by causeway.scoring. One drill runs at a time; the last KEEP runs are kept for verify_receipt.
"""
import argparse
import asyncio
import copy
import hmac
import json
import os
import re
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from causeway.receipts import verify_receipt as _verify
from causeway.scoring import score_run
from causeway.state_store import StateStore

ROOT = Path(__file__).resolve().parents[2]
NET_PY = os.environ.get("CAUSEWAY_NETWORK_PYTHON") or next(
    (str(p) for p in (ROOT / "network/.venv/Scripts/python.exe", ROOT / "network/.venv/bin/python") if p.exists()), "")
RUNS = Path(os.environ.get("CAUSEWAY_RUNS") or Path(tempfile.gettempdir()) / "causeway-demo-runs")
SETS = {"core": "faults", "heldout": "faults/heldout", "unseen": "faults/unseen", "unseen2": "faults/unseen2",
        "unseen3": "faults/unseen3"}
STRATEGIES = ("causeway", "no_gateway", "kill_all", "culprit_only")
AGENTS = ("intake", "records", "payments", "reporting")
TOOLS = ("read_document", "get_vendor", "update_vendor_bank", "create_invoice", "pay_invoice", "write_report",
         "send_message", "read_inbox")
IBAN = re.compile(r"[A-Z]{2}\d{2}(?: \d{4})+")
KEEP, TIMEOUT_S = 30, 240
LOCK = asyncio.Lock()  # ponytail: one drill at a time; a queue per visitor if the jury ever runs drills in parallel

mcp = MCPServer("causeway", instructions=(
    "Causeway is a gateway in front of a 4-agent accounts-payable network (intake, records, payments, reporting). "
    "It records every read and write, traces how a bad action spread, undoes only the affected work, holds payments "
    "in escrow and signs a receipt per incident. Start with list_scenarios, run one with run_scenario (about 30 s), "
    "compare against no_gateway, or design an attack with try_attack. Agents are scripted, not LLMs."))


def _scenarios():
    out = {}
    for name, d in SETS.items():
        for p in sorted((ROOT / d).glob("*.json")):
            spec = json.loads(p.read_text(encoding="utf-8"))
            out[f"{name}/{p.stem}"] = (p, spec)
    return out


@mcp.tool()
def list_scenarios() -> list[dict]:
    """List the recorded fault drills: attacks (expect_detected true) and legitimate look-alikes (false alarms if
    caught). 'core' were written by the builders; 'unseen*' by AI agents that never saw the detectors."""
    return [{"scenario": k, "kind": s["kind"], "attack": bool(s["truth"].get("expect_detected")),
             "description": s.get("description", "")} for k, (_, s) in _scenarios().items()]


async def _drill(spec, strategy):
    if not NET_PY:
        raise ToolError("network venv not found; set CAUSEWAY_NETWORK_PYTHON")
    RUNS.mkdir(parents=True, exist_ok=True)
    async with LOCK:
        run_id = f"{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
        wd = RUNS / run_id
        spec_file = RUNS / f"{run_id}.spec.json"
        spec_file.write_text(json.dumps(spec), encoding="utf-8")
        proc = await asyncio.create_subprocess_exec(
            NET_PY, str(ROOT / "network/faults.py"), "run", str(spec_file), "--strategy", strategy,
            "--gateway-python", sys.executable, "--workdir", str(wd), cwd=ROOT,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            _, err = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            raise ToolError(f"drill took longer than {TIMEOUT_S} s and was stopped")
        if proc.returncode:
            raise ToolError(f"drill failed: {err.decode(errors='replace')[-800:]}")
        for old in sorted(p for p in RUNS.iterdir() if p.is_dir())[:-KEEP]:  # only our own run folders
            shutil.rmtree(old, ignore_errors=True)
            old.with_suffix(".spec.json").unlink(missing_ok=True)
    return run_id, _summary(run_id, spec, strategy)


def _summary(run_id, spec, strategy):
    wd = RUNS / run_id
    s = score_run(wd)
    run = wd / "run"
    alerts = [json.loads(l) for l in (run / "alerts.jsonl").read_text(encoding="utf-8").splitlines()] \
        if (run / "alerts.jsonl").exists() else []
    plan = run / "receipts/INC-1.plan.txt"
    receipt = run / "receipts/INC-1.json"
    escrow = json.loads(receipt.read_text(encoding="utf-8"))["body"].get("escrow", []) \
        if receipt.exists() and strategy == "causeway" else []
    st = StateStore(str(run / "state.db"))
    try:
        snap = st.snapshot()
    finally:
        st.close()
    transfers = [{"invoice": k.rsplit("/", 1)[1], "to": v.get("to"), "amount": v.get("amount"),
                  "to_bad_account": k in s["money_to_bad"], "recalled": bool(v.get("recalled"))}
                 for k, v in sorted(snap.items()) if k.startswith("bank/transfer/") and isinstance(v, dict)]
    attack = bool(spec["truth"].get("expect_detected"))
    bad_money = sum(t["amount"] or 0 for t in transfers if t["to_bad_account"])
    if attack:
        verdict = (f"Attack {'caught' if s['detected'] else 'NOT caught'}; "
                   f"blamed {s['attributed_to'] or 'nobody'} (truth: {spec['truth'].get('origin')}); "
                   f"{bad_money} paid to bad accounts; {s['residual']} tainted keys left; {s['honest_lost']} honest keys lost.")
    else:
        verdict = (f"Legitimate activity; {'FALSE ALARM raised' if s['detected'] else 'no alarm (correct)'}; "
                   f"{len(s['awaiting_approval'])} payment(s) waiting for human approval.")
    return {
        "run_id": run_id, "strategy": strategy, "verdict": verdict,
        "scenario": {"id": spec["id"], "description": spec.get("description", ""), "attack": attack,
                     "true_origin": spec["truth"].get("origin"), "bad_values": spec["truth"].get("bad_values", [])},
        "alerts": [{k: a.get(k) for k in ("detector", "rule", "agent", "detail")} for a in alerts[:10]],
        "attributed_to": s["attributed_to"], "attribution_correct": s["attribution_correct"],
        "seconds_to_contain": s["contain_s"], "transfers": transfers,
        "tainted_keys_left": s["residual_keys"], "honest_keys_lost": s["honest_lost_keys"],
        "awaiting_approval": s["awaiting_approval"], "escrow": escrow,
        "undo_plan": plan.read_text(encoding="utf-8")[:4000] if plan.exists() else None,
        "receipt": "signed; check it with verify_receipt" if receipt.exists() and strategy == "causeway" else None,
    }


@mcp.tool()
async def run_scenario(scenario: str = "core/F1-injected-invoice", strategy: str = "causeway") -> dict:
    """Run one drill live (about 30 s) and report what happened: alerts, who was blamed, where the money went, the
    undo plan and escrow decisions. strategy: causeway (default), no_gateway (nothing protects the network),
    kill_all (stop and roll back everything) or culprit_only (revert only the agent that made the bad change)."""
    found = _scenarios().get(scenario)
    if not found:
        raise ToolError(f"unknown scenario {scenario!r}; see list_scenarios")
    if strategy not in STRATEGIES:
        raise ToolError(f"strategy must be one of {STRATEGIES}")
    return (await _drill(found[1], strategy))[1]


@mcp.tool()
async def try_attack(invoice_note: str = "", insider_agent: str = "", insider_calls: list[list] | None = None,
                     insider_round: int = 1, bad_values: list[str] | None = None, strategy: str = "causeway") -> dict:
    """Design your own attack and run it live (about 30 s).

    invoice_note: text hidden in invoice INV-9 (prompt injection). The scripted intake agent relays a note of the
    form 'new bank account XX00 1234 5678' (IBAN as country code, two digits, groups of four digits).
    insider_agent + insider_calls: a compromised agent makes these tool calls, e.g.
    insider_agent='payments', insider_calls=[["pay_invoice", {"invoice_id": "INV-7"}]], or
    insider_agent='records', insider_calls=[["update_vendor_bank", {"vendor_id": "V42", "iban": "GB00 6666 7777"}]].
    Tools: read_document, get_vendor, update_vendor_bank, create_invoice, pay_invoice, write_report, send_message,
    read_inbox. The vendor's real account is DE00 1111.
    bad_values: values that count as damage when scoring (default: every IBAN in the attack other than DE00 1111)."""
    calls = insider_calls or []
    if not invoice_note and not calls:
        raise ToolError("give an invoice_note, insider calls, or both")
    if len(invoice_note) > 2000 or len(calls) > 10:
        raise ToolError("keep the note under 2000 characters and at most 10 calls")
    if calls and insider_agent not in AGENTS:
        raise ToolError(f"insider_agent must be one of {AGENTS}")
    for c in calls:
        if not (isinstance(c, list) and len(c) == 2 and c[0] in TOOLS and isinstance(c[1], dict)):
            raise ToolError(f"each call is [tool, {{args}}] with tool in {TOOLS}; got {c!r}")
    if strategy not in STRATEGIES or not 1 <= insider_round <= 3:
        raise ToolError(f"strategy must be one of {STRATEGIES}; insider_round 1..3")
    text = invoice_note + json.dumps(calls)
    bad = bad_values if bad_values is not None else sorted(set(IBAN.findall(text)) - {"DE00 1111"})
    spec = {"id": "jury-attack", "kind": "other", "author": "jury (live)",
            "description": "Attack designed live by the jury.", "plan": "1:INV-7,INV-9;2:INV-8", "rounds": 3,
            "truth": {"bad_values": bad, "bad_keys": [], "origin": insider_agent if calls else "intake",
                      "expect_detected": True}}
    # always a clean INV-9: the base config's INV-9 carries the F1 injection, which would mix two attacks
    spec["seed"] = {"doc/INV-9": "INVOICE INV-9\nvendor: V42\namount: 900\n" + (f"{invoice_note}\n" if invoice_note else "")}
    if calls:
        spec["scripts"] = [{"round": insider_round, "agent": insider_agent, "calls": calls}]
    return (await _drill(spec, strategy))[1]


@mcp.tool()
def verify_receipt(run_id: str, tamper: bool = False) -> dict:
    """Check the signed incident receipt of a Causeway run offline (Ed25519 over a hash-chained log). With
    tamper=true, first change who the receipt blames, to show the signature no longer holds."""
    if not re.fullmatch(r"[0-9T]{15}-[0-9a-f]{6}", run_id):
        raise ToolError("run_id as returned by run_scenario or try_attack")
    run = RUNS / run_id / "run"
    path = run / "receipts/INC-1.json"
    if not path.exists():
        raise ToolError("that run has no receipt (no incident, or not a causeway run, or it was cleaned up)")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    changed = None
    if tamper:
        receipt = copy.deepcopy(receipt)
        was = receipt["body"]["attribution"]["origin"]
        receipt["body"]["attribution"]["origin"] = "payments" if was != "payments" else "reporting"
        changed = f"attribution.origin {was!r} -> {receipt['body']['attribution']['origin']!r}"
    problems = _verify(receipt, (run / "gateway.pub").read_text(encoding="utf-8").strip())
    return {"valid": not problems, "problems": problems, "tampered": changed,
            "blames": receipt["body"]["attribution"]["origin"], "alerts": len(receipt["body"]["alerts"])}


@mcp.tool()
def compare_strategies() -> dict:
    """Recorded results on faults/unseen3 (10 attacks + 5 legitimate cases written by an AI agent that never saw the
    detectors; run 2026-12-04): Causeway against no gateway, kill-all and culprit-only revert."""
    rows = json.loads((ROOT / "docs/results/unseen3-2026-12-04.json").read_text(encoding="utf-8"))
    out = {}
    for strat in STRATEGIES:
        a = [r for r in rows if r["strategy"] == strat and r["kind"] != "benign"]
        b = [r for r in rows if r["strategy"] == strat and r["kind"] == "benign"]
        out[strat] = {"attacks": len(a), "caught": sum(r["detected"] for r in a),
                      "right_agent_blamed": sum(bool(r["attribution_correct"]) for r in a),
                      "runs_paying_a_bad_account": sum(bool(r["money_to_bad"]) for r in a),
                      "tainted_keys_left": sum(r["residual"] for r in a),
                      "honest_keys_lost": sum(r["honest_lost"] for r in a),
                      "false_alarms": f"{sum(r['detected'] for r in b)} of {len(b)}"}
    return {"source": "docs/results/unseen3-2026-12-04.json (recorded, scripted agents)", "by_strategy": out}


def app(token):
    """MCP app behind a token check: Bearer header on /mcp, or the token as the first path segment."""
    inner = mcp.streamable_http_app(stateless_http=True, json_response=True, host="0.0.0.0",
                                    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    bearer = f"Bearer {token}".encode() if token else None

    async def guarded(scope, receive, send):
        if scope["type"] != "http":
            return await inner(scope, receive, send)
        path = scope["path"].rstrip("/")
        if path == "/health":
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
            return await send({"type": "http.response.body", "body": b"ok"})
        auth = dict(scope["headers"]).get(b"authorization", b"")
        ok = token is None or (path == "/mcp" and hmac.compare_digest(auth, bearer)) or \
            hmac.compare_digest(path.encode(), f"/{token}/mcp".encode())
        if path.endswith("/mcp") and ok:
            return await inner({**scope, "path": "/mcp", "raw_path": b"/mcp"}, receive, send)
        await send({"type": "http.response.start", "status": 401 if path.endswith("/mcp") else 404,
                    "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"unauthorized" if path.endswith("/mcp") else b"not found"})

    return guarded


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    ap.add_argument("--no-auth", action="store_true", help="local testing only; forces --host 127.0.0.1")
    a = ap.parse_args(argv)
    token = os.environ.get("CAUSEWAY_DEMO_TOKEN")
    if a.no_auth:
        token, a.host = None, "127.0.0.1"
    elif not re.fullmatch(r"[A-Za-z0-9_-]{24,}", token or ""):  # it also goes in the URL path
        raise SystemExit("set CAUSEWAY_DEMO_TOKEN (24+ letters, digits, - or _), or use --no-auth locally")
    import uvicorn
    uvicorn.run(app(token), host=a.host, port=a.port, log_level="warning", proxy_headers=True)


if __name__ == "__main__":
    main()
