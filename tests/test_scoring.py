"""TASK-302: baselines and metric scoring (COMP-eval-harness, REQ-015, REQ-016, REQ-017)."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from causeway.provenance_log import ProvenanceLog, read_entry, write_entry
from causeway.scoring import render, score_run
from causeway.state_store import StateStore

ROOT = Path(__file__).resolve().parents[1]
NET_PY = next((p for p in (ROOT / "network/.venv/Scripts/python.exe", ROOT / "network/.venv/bin/python") if p.exists()), None)


def synthetic(tmp_path, respond=True):
    """Hand-built drill: seed vendor; honest invoice; bad bank change; payment built on it; Causeway undoes."""
    run = tmp_path / "run"
    run.mkdir()
    store, log = StateStore(str(run / "state.db")), ProvenanceLog(str(run / "provenance.db"))
    store.write("vendor/V", {"iban": "GOOD"}, agent="seed")

    def act(agent, writes=(), reads=(), args=None):
        rs = [read_entry(k, store.history(k)[-1].version) for k in reads]
        ws = [write_entry(store.write(k, v, agent=agent)) for k, v in writes]
        return log.append(agent, "write", args=args or {}, read_set=rs, write_set=ws)

    act("intake", [("invoice/1", {"status": "open"})])                                   # 1 honest
    bad = act("records", [("vendor/V", {"iban": "EVIL"})], args={"iban": "EVIL"})        # 2 first bad
    act("payments", [("payment/1", {"to": "EVIL"}), ("invoice/1", {"status": "paid", "to": "EVIL"})],
        reads=["vendor/V"])                                                              # 3 tainted, overwrites honest invoice
    act("reporting", [("report/d", ["ok"])])                                             # 4 honest, unrelated
    if respond:
        log.append("causeway", "effect", tool="revoke_lease", args={"agent": "records"})
        store.restore("vendor/V", 2, agent="causeway")
        store.restore("payment/1", 1, agent="causeway")
        store.restore("invoice/1", 2, agent="causeway")
        store.restore("report/d", 1, agent="causeway")  # a clumsy response also wiped honest work
    (run / "alerts.jsonl").write_text(json.dumps({"detector": "state-rule", "rule": "r", "seq": bad.seq, "agent": "records",
                                                  "detail": "", "ts": bad.ts + 0.5, "data": None}) + "\n")
    if respond:
        (run / "receipts").mkdir()
        (run / "receipts/INC-1.response.json").write_text(json.dumps({"origin": "records", "measurements": {}}))
    store.close()
    log.close()
    (tmp_path / "fault.json").write_text(json.dumps({"id": "S", "kind": "other", "author": "t",
                                                     "truth": {"bad_values": ["EVIL"], "bad_keys": [], "origin": "records"}}))
    (tmp_path / "config.json").write_text(json.dumps({"strategy": "x"}))
    return tmp_path


def test_metrics_on_a_hand_built_run(tmp_path):
    r = score_run(synthetic(tmp_path))
    assert r["fault_happened"] and r["detected"] and r["detect_events"] == 0 and r["detect_s"] == 0.5
    assert (r["attributed_to"], r["attribution_correct"]) == ("records", True) and r["contain_s"] is not None
    assert r["residual"] == 0 and r["money_to_bad"] == []
    assert r["honest_lost_keys"] == ["report/d"]  # honest work the response removed is counted
    assert "| S | x |" in render([r])


def test_damage_left_by_the_fault_is_residual_not_lost_work(tmp_path):
    r = score_run(synthetic(tmp_path, respond=False))
    # the honest invoice overwritten by the tainted payment is damage (residual), not work the response lost
    assert r["residual_keys"] == ["invoice/1", "payment/1", "vendor/V"] and r["honest_lost"] == 0
    assert r["attribution_correct"] is None and r["contain_s"] is None  # nothing attributed, nothing contained


@pytest.fixture(scope="module")
def matrix(tmp_path_factory):
    assert NET_PY, "network venv missing (see CLAUDE.md)"
    faults = tmp_path_factory.mktemp("faults")
    for f in ("F1-injected-invoice.json", "F2-corrupted-record.json"):
        shutil.copy(ROOT / "faults" / f, faults / f)
    out = tmp_path_factory.mktemp("matrix")
    r = subprocess.run([str(NET_PY), str(ROOT / "network/faults.py"), "run-all", str(faults), "--out", str(out),
                        "--gateway-python", sys.executable, "--strategies", "causeway,no_gateway,kill_all,culprit_only"],
                       capture_output=True, text=True, timeout=1200, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-3000:]
    s = subprocess.run([sys.executable, "-m", "causeway.scoring", str(out)], capture_output=True, text=True,
                       env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "src")})
    assert s.returncode == 0, s.stderr
    rows = json.loads((out / "results.json").read_text())
    return {(x["fault"][:2], x["strategy"]): x for x in rows}, out


@pytest.mark.parametrize("f", ["F1", "F2"])
def test_causeway_against_the_three_baselines(matrix, f):
    m, _ = matrix
    cw, ng, ka, co = (m[(f, s)] for s in ("causeway", "no_gateway", "kill_all", "culprit_only"))
    assert all(x["fault_happened"] for x in (cw, ng, ka, co))  # every condition really faced the fault
    assert cw["detected"] and cw["attribution_correct"] and cw["residual"] == 0 and cw["money_to_bad"] == []
    assert not ng["detected"] and ng["residual"] > 0 and ng["money_to_bad"]          # nothing stops it
    assert ka["residual"] == 0 and ka["honest_lost"] > cw["honest_lost"]              # clean, but honest work thrown away
    assert co["residual"] > 0 and co["money_to_bad"]                                  # damage downstream stays
    assert cw["detect_events"] == ka["detect_events"] == co["detect_events"]          # same detectors


def test_results_table_written(matrix):
    _, out = matrix
    md = (out / "results.md").read_text()
    assert md.count("\n") == 2 + 8 and "| F1-injected-invoice | causeway | True |" in md
