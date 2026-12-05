"""Start the Causeway gateway for a network described by a JSON config (TASK-102 wiring; generic).

    python -m causeway.serve CONFIG.json --workdir DIR --port PORT

Config: {"agents": [...], "backends": {name: {"cmd": [...], "env": {...}}}, "seed": {key: value},
         "detectors": {"state_rules": [...], "spend_limits": {...}, "taint": {...}},
         "escrow": {"pattern": "payment/*", "delay_events": 4, "approval_reads": ["vendor/*"]}, "response": {"delay_events": 0}}
Paths in "cmd" may use {python} (this interpreter) and {root} (directory of the config file).
State, provenance log and leases go to DIR (state.db, provenance.db, leases.db). Seed values are written
to the state store before any agent connects (as agent "seed"; they are the world's starting state, not
events). Every configured agent gets a lease; the mailbox is always attached. Detector alerts go to
DIR/alerts.jsonl. With "response", incidents are handled automatically and signed receipts go to
DIR/receipts/ (signing key DIR/gateway.key; public key in DIR/gateway.pub); "response": {"undo": "approve"} makes
each undo plan wait for a human decision in DIR/approvals.jsonl (TASK-317). DIR must not hold an earlier run (TASK-321).
"""
import argparse
import json
import sys
from pathlib import Path

from causeway.detectors import Monitor, from_config
from causeway.escrow import Escrow
from causeway.incident import Responder
from causeway.leases import LeaseManager
from causeway.mailbox_server import IDENTITY_PARAMS, MSG_TOOLS
from causeway.mcp_proxy import Gateway, build_app
from causeway.provenance_log import ProvenanceLog
from causeway.receipts import Signer
from causeway.state_store import StateStore


RUN_FILES = ("state.db", "provenance.db", "leases.db", "alerts.jsonl", "approvals.jsonl", "receipts")


def build(config_path, workdir):
    config_path, workdir = Path(config_path).resolve(), Path(workdir)
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    leftovers = [n for n in RUN_FILES if (workdir / n).exists()]
    if leftovers:  # TASK-321: old state, alerts or approvals would leak into this run and its scores
        raise SystemExit(f"workdir {workdir} already holds a run ({', '.join(leftovers)}); use a fresh directory")
    workdir.mkdir(parents=True, exist_ok=True)
    state = workdir / "state.db"
    store = StateStore(str(state))
    for key, value in cfg.get("seed", {}).items():
        store.write(key, value, agent="seed")
    store.close()
    log = ProvenanceLog(str(workdir / "provenance.db"))
    leases = LeaseManager(str(workdir / "leases.db"), log=log)
    agents = cfg["agents"]
    for a in agents:
        leases.issue(a)
    fill = {"python": sys.executable, "root": str(config_path.parent)}
    backends = {name: ([part.format(**fill) for part in b["cmd"]], b.get("env")) for name, b in cfg["backends"].items()}
    backends["mailbox"] = ([sys.executable, "-m", "causeway.mailbox_server"], {"CAUSEWAY_AGENTS": ",".join(agents)})
    monitor = Monitor(from_config(cfg.get("detectors", {})), sink=str(workdir / "alerts.jsonl"))
    gateway = Gateway(str(state), log, backends, identity_params=IDENTITY_PARAMS, msg_tools=MSG_TOOLS,
                      guards=[leases.guard], lease_of=leases.active, observers=[monitor])
    escrow = None
    if "escrow" in cfg:  # after the detectors, so holds are decided with the latest alerts
        escrow = Escrow(log, lambda: monitor.alerts, approvals_path=workdir / "approvals.jsonl", **cfg["escrow"])
        gateway.observers.append(escrow)
    if "response" in cfg:
        signer = Signer.load_or_create(str(workdir / "gateway.key"))
        (workdir / "gateway.pub").write_text(signer.public_hex, encoding="utf-8")
        responder = Responder(monitor, leases, escrow, signer, workdir / "receipts", msg_tools=MSG_TOOLS,
                              approvals_path=workdir / "approvals.jsonl", **cfg["response"])
        gateway.after_call.append(responder)
        gateway.guards.append(responder.guard)
        if responder.undo == "approve":
            gateway.tick_s = 1.0  # decisions on pending undo plans are read even while no agent is calling
    return gateway, agents


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("config")
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args(argv)
    import uvicorn
    gateway, agents = build(a.config, a.workdir)
    uvicorn.run(build_app(gateway, agents), host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
