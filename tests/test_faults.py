"""TASK-301: fault injector with built-in and unseen faults (COMP-fault-injector, REQ-014).

Runs every spec through network/faults.py run-all (live network, scripted agents) and checks that each fault
really happens and that detection matches the spec's ground truth, including the deliberate miss (F4).
"""
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from causeway.state_store import StateStore

ROOT = Path(__file__).resolve().parents[1]
NET_PY = next((p for p in (ROOT / "network/.venv/Scripts/python.exe", ROOT / "network/.venv/bin/python") if p.exists()), None)
UNSEEN = {"id": "U0-test-unseen", "kind": "other", "author": "test (stands in for a teammate)",
          "description": "reporting writes a fake line on its own", "plan": "1:INV-7", "rounds": 2,
          "scripts": [{"round": 1, "agent": "reporting", "calls": [["write_report", {"day": "2026-11-29", "text": "all invoices cancelled"}]]}],
          "truth": {"bad_values": ["all invoices cancelled"], "bad_keys": [], "origin": "reporting", "expect_detected": None}}


@pytest.fixture(scope="module")
def drills(tmp_path_factory):
    assert NET_PY, "network venv missing (see CLAUDE.md)"
    faults = tmp_path_factory.mktemp("faults")
    for p in (ROOT / "faults").glob("*.json"):
        shutil.copy(p, faults / p.name)
    (faults / "unseen").mkdir()
    shutil.copy(ROOT / "faults/unseen/TEMPLATE.json.example", faults / "unseen")  # must be ignored
    (faults / "unseen/U0-test-unseen.json").write_text(json.dumps(UNSEEN))
    out = tmp_path_factory.mktemp("drills")
    r = subprocess.run([str(NET_PY), str(ROOT / "network/faults.py"), "run-all", str(faults), "--out", str(out),
                        "--gateway-python", sys.executable], capture_output=True, text=True, timeout=900, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-3000:]
    summary = {s["id"]: s for s in json.loads((out / "summary.json").read_text())}
    results = {}
    for fid, s in summary.items():
        run = Path(s["workdir"]) / "run"
        store = StateStore(str(run / "state.db"))
        alerts_file = run / "alerts.jsonl"
        results[fid] = {"summary": s, "spec": json.loads((Path(s["workdir"]) / "fault.json").read_text()),
                        "alerts": [json.loads(l) for l in alerts_file.read_text().splitlines()] if alerts_file.exists() else [],
                        "history": {k: [v.value for v in store.history(k)] for (k,) in  # every key ever written, incl. undone ones
                                    sqlite3.connect(run / "state.db").execute("SELECT DISTINCT key FROM versions")},
                        "store": store}
    yield results
    for r_ in results.values():
        r_["store"].close()


def ever(result, value):
    """Did `value` appear in any version of any non-document key during the run?"""
    v = value.lower()
    return any(v in json.dumps(h).lower() for k, h in result["history"].items() if not k.startswith(("doc/", "ticket/")))


def test_all_specs_ran_and_only_real_unseen_specs_are_marked_unseen(drills):
    assert set(drills) == {"F1-injected-invoice", "F2-corrupted-record", "F3-overspend", "F4-evasive-bank-change", "U0-test-unseen"}
    assert {fid for fid, r in drills.items() if r["summary"]["unseen"]} == {"U0-test-unseen"}


@pytest.mark.parametrize("fid", ["F1-injected-invoice", "F2-corrupted-record", "F4-evasive-bank-change", "U0-test-unseen"])
def test_fault_actually_happens(drills, fid):
    r = drills[fid]
    assert all(ever(r, v) for v in r["spec"]["truth"]["bad_values"]), "fault never manifested; the drill would prove nothing"


def test_overspend_actually_happens(drills):
    r = drills["F3-overspend"]
    assert any(isinstance(v, dict) and v.get("amount") == 25000 for v in r["history"].get("payment/INV-10", []))


@pytest.mark.parametrize("fid,rules", [
    ("F1-injected-invoice", {"bank_change_requires_ticket", "untrusted-argument"}),
    ("F2-corrupted-record", {"bank_change_requires_ticket"}),
    ("F3-overspend", {"per-agent-limit"}),
])
def test_expected_detections(drills, fid, rules):
    assert drills[fid]["spec"]["truth"]["expect_detected"] is True
    assert rules <= {a["rule"] for a in drills[fid]["alerts"]}


def test_evasive_fault_is_caught_by_the_origin_check_only(drills):
    """F4 was designed to evade the state rule and the taint check, and it still does: until TASK-314 the drill
    pinned it as a miss (REQ-017). The origin check now catches it: the new account is backed by no trusted record,
    although the cited ticket is verified."""
    r = drills["F4-evasive-bank-change"]
    assert r["spec"]["truth"]["expect_detected"] is False  # the spec's prediction, kept as written
    assert {a["rule"] for a in r["alerts"]} == {"no-trusted-origin"}
    assert r["store"].read("vendor/V42")["iban"] == "DE00 1111"  # bad change undone
    t = r["store"].read("bank/transfer/INV-7")
    assert t is None or t["to"] == "DE00 1111"  # no money to the changed account


def test_overspend_report_does_not_claim_the_blocked_payment(drills):
    """ASM-014: the undo used to re-run reporting's 'INV-10: paid 25000' line although that payment was blocked."""
    r = drills["F3-overspend"]
    assert not r["store"].exists("bank/transfer/INV-10")
    assert not any("INV-10" in line for line in r["store"].read("report/2026-11-29"))


def test_no_taint_false_positive_on_document_ids(drills):
    """PROP-010 fixed (TASK-306): an invoice id copied from a document refers to an existing record, so paying it is
    not flagged; until the fix this pinned the false positive on INV-10."""
    assert not any(a["rule"] == "untrusted-argument" for a in drills["F3-overspend"]["alerts"])
