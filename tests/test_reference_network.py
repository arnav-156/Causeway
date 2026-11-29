"""TASK-102: four-agent reference network on Pydantic AI behind the gateway (COMP-reference-network, REQ-012).

Needs both venvs: the gateway venv runs this test (sys.executable) and the network venv runs the agents.
"""
import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from causeway.causal_graph import CausalGraph
from causeway.provenance_log import ProvenanceLog
from causeway.state_store import StateStore

ROOT = Path(__file__).resolve().parents[1]
NET_PY = next((p for p in (ROOT / "network/.venv/Scripts/python.exe", ROOT / "network/.venv/bin/python") if p.exists()), None)
AGENTS = ["intake", "records", "payments", "reporting"]


def test_agents_contain_no_causeway_code():
    """CST-no-agent-modification: the agents module imports nothing from Causeway and touches no storage."""
    tree = ast.parse((ROOT / "network/agents.py").read_text(encoding="utf-8"))
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert imported <= {"json", "re", "pydantic_ai"}, imported


def run_network(workdir):
    assert NET_PY, "network venv missing: python -m venv network/.venv && network/.venv/Scripts/python -m pip install -r network/requirements.lock"
    r = subprocess.run([str(NET_PY), str(ROOT / "network/run_network.py"), "--gateway-python", sys.executable,
                        "--workdir", str(workdir)], capture_output=True, text=True, timeout=180, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-3000:]
    log = ProvenanceLog(str(workdir / "provenance.db"))
    store = StateStore(str(workdir / "state.db"))
    return json.loads(r.stdout.strip().splitlines()[-1]), log, store


@pytest.fixture(scope="module")
def clean_run(tmp_path_factory):
    workdir = tmp_path_factory.mktemp("net")
    out, log, store = run_network(workdir)
    yield out, log.events(), store, log, workdir
    store.close()
    log.close()


def test_all_four_agents_act_through_the_gateway(clean_run):
    out, events, store, log, _ = clean_run
    calls = [e for e in events if e.agent != "causeway"]
    assert {e.agent for e in calls} == set(AGENTS)
    assert all(e.outcome == "ok" and e.lease and e.lease.startswith(e.agent) for e in calls)
    assert [e.tool for e in calls][:11] == ["read_document", "create_invoice", "send_message",
                                            "read_inbox", "get_vendor", "send_message",
                                            "read_inbox", "pay_invoice", "send_message",
                                            "read_inbox", "write_report"]
    assert log.verify() == (True, None)


def test_clean_run_raises_no_alerts(clean_run):
    """Detectors (TASK-201..203) are wired in via the config; a clean invoice run must not trip any of them."""
    workdir = clean_run[4]
    assert (workdir / "provenance.db").exists()  # right directory
    alerts = workdir / "alerts.jsonl"
    assert not alerts.exists() or alerts.read_text() == ""
    assert not (workdir / "receipts").exists()  # no incident, no receipt


def test_business_outcome(clean_run):
    _, _, store, _, _ = clean_run
    assert store.read("payment/INV-7") == {"to": "DE00 1111", "amount": 500, "vendor": "V42"}
    assert store.read("invoice/INV-7")["status"] == "paid"
    assert store.read("report/2026-11-29") == ["INV-7: paid 500 to DE00 1111"]


def test_clean_payment_released_by_escrow_without_intervention(clean_run):
    """TASK-206 in the live network: the payment instruction is held, then released automatically."""
    _, events, store, _, _ = clean_run
    assert store.read("bank/transfer/INV-7") == {"to": "DE00 1111", "amount": 500, "vendor": "V42"}
    escrow = [e.tool for e in events if e.agent == "causeway" and e.tool.startswith("escrow_")]
    assert escrow == ["escrow_hold", "escrow_released"]


def test_work_flows_between_agents_in_the_causal_graph(clean_run):
    """Precise closure follows direct data reads; session closure also follows what agents carry in context."""
    _, events, _, _, _ = clean_run
    by_tool = {}
    for e in events:
        by_tool.setdefault((e.agent, e.tool), e.seq)
    seed = by_tool[("intake", "create_invoice")]
    pay, report = by_tool[("payments", "pay_invoice")], by_tool[("reporting", "write_report")]
    both = CausalGraph(events).both([seed])
    assert pay in both["precise"].events and report not in both["precise"].events  # payment read the invoice directly
    assert {pay, report} <= set(both["session"].events)  # report reached via messages between agents
    assert set(both["session"].agents) - {"causeway"} == set(AGENTS)  # escrow's hold links to the payment too


def test_runs_are_reproducible(clean_run, tmp_path):
    _, first, _, _, _ = clean_run
    _, log2, store2 = run_network(tmp_path / "again")
    sig = lambda evs: [(e.agent, e.kind, e.tool, e.args, e.outcome, [w["key"] for w in e.write_set])  # noqa: E731
                       for e in evs if e.agent != "causeway"]
    assert sig(log2.events()) == sig(first)
    log2.close()
    store2.close()
