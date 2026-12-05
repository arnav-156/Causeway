"""TASK-317 (REQ-008) on the live reference network: with response.undo="approve" the TASK-208 incident is contained at
once, its undo plan is shown and not applied until a human approves it through the escrow CLI; then it is applied."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from causeway.receipts import verify_receipt
from causeway.state_store import StateStore

ROOT = Path(__file__).resolve().parents[1]
NET_PY = next((p for p in (ROOT / "network/.venv/Scripts/python.exe", ROOT / "network/.venv/bin/python") if p.exists()), None)


def test_plan_waits_for_approval_then_is_applied(tmp_path):
    assert NET_PY, "network venv missing (see CLAUDE.md)"
    cfg = json.loads((ROOT / "network/config.json").read_text(encoding="utf-8"))
    cfg["response"]["undo"] = "approve"
    for b in cfg["backends"].values():
        b["cmd"] = [p.replace("{root}", str(ROOT / "network")) for p in b["cmd"]]
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    w = tmp_path / "run"
    net = subprocess.Popen([str(NET_PY), str(ROOT / "network/run_network.py"), "--gateway-python", sys.executable,
                            "--config", str(tmp_path / "config.json"), "--workdir", str(w),
                            "--plan", "1:INV-7,INV-9;2:INV-8", "--rounds", "10"],
                           cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        plan, receipt = w / "receipts/INC-1.plan.txt", w / "receipts/INC-1.json"
        deadline = time.time() + 180
        while not plan.exists() and net.poll() is None and time.time() < deadline:
            time.sleep(0.05)
        text = plan.read_text(encoding="utf-8")
        assert "awaiting approval" in text and "vendor/V42" in text
        time.sleep(0.3)
        assert not receipt.exists()  # shown, not applied
        rev = re.search(r"revision (\d+)", text).group(1)
        subprocess.run([sys.executable, "-m", "causeway.escrow", "approve", str(w), "undo/INC-1", "--version", rev],
                       cwd=ROOT, check=True, capture_output=True,
                       env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
        out, err = net.communicate(timeout=300)
    finally:
        if net.poll() is None:
            net.kill()
    assert net.returncode == 0, err[-3000:]
    body = json.loads(receipt.read_text(encoding="utf-8"))
    assert verify_receipt(body) == [] and body["body"]["undo_plan"]["decision"] == "approve"
    s = StateStore(str(w / "state.db"))
    try:
        assert s.read("vendor/V42")["iban"] == "DE00 1111"
        assert {k: v["to"] for k, v in s.snapshot().items() if k.startswith("bank/transfer/")} == {
            "bank/transfer/INV-7": "DE00 1111", "bank/transfer/INV-9": "DE00 1111"}
    finally:
        s.close()
