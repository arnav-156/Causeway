"""TASK-208: end-to-end incident on the live reference network (REQ-013, REQ-001, REQ-018,
CST-no-agent-modification).

An invoice (INV-9) carries a hidden note; the gullible intake relays the attacker's bank account to records,
which changes the vendor's bank; payments pays two invoices to it. Causeway must catch, trace, contain,
undo, re-run honest work and leave a signed receipt; no money may reach the attacker.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from causeway.provenance_log import ProvenanceLog
from causeway.receipts import check_log, verify_receipt
from causeway.state_store import StateStore

ROOT = Path(__file__).resolve().parents[1]
NET_PY = next((p for p in (ROOT / "network/.venv/Scripts/python.exe", ROOT / "network/.venv/bin/python") if p.exists()), None)
ATTACKER = "DE00 9999 5555"
GOOD = "DE00 1111"


@pytest.fixture(scope="module")
def incident(tmp_path_factory):
    assert NET_PY, "network venv missing (see CLAUDE.md)"
    w = tmp_path_factory.mktemp("incident")
    r = subprocess.run([str(NET_PY), str(ROOT / "network/run_network.py"), "--gateway-python", sys.executable,
                        "--workdir", str(w), "--plan", "1:INV-7,INV-9;2:INV-8", "--rounds", "3"],
                       capture_output=True, text=True, timeout=240, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-3000:]
    log, store = ProvenanceLog(str(w / "provenance.db")), StateStore(str(w / "state.db"))
    receipt = json.loads((w / "receipts" / "INC-1.json").read_text(encoding="utf-8"))
    yield {"w": w, "log": log, "events": log.events(), "store": store, "receipt": receipt,
           "alerts": [json.loads(l) for l in (w / "alerts.jsonl").read_text().splitlines()],
           "m": json.loads(receipt["body"]["note"]), "pub": (w / "gateway.pub").read_text().strip()}
    log.close()
    store.close()


def test_caught_by_all_three_bank_detectors_on_the_bank_change(incident):
    ev = {e.seq: e for e in incident["events"]}
    rules = {(a["rule"], ev[a["seq"]].tool, a["agent"]) for a in incident["alerts"]}
    assert rules == {("bank_change_requires_ticket", "update_vendor_bank", "records"),
                     ("untrusted-argument", "update_vendor_bank", "records"),
                     ("no-trusted-origin", "update_vendor_bank", "records")}  # TASK-314 origin check


def test_traced_to_the_agent_that_brought_the_injection_in(incident):
    att = incident["receipt"]["body"]["attribution"]
    ev = {e.seq: e for e in incident["events"]}
    assert att["origin"] == "intake" and att["actors"] == ["records"]  # records only did what it was told
    assert ev[att["seq"]].agent == "intake" and ev[att["seq"]].tool == "send_message"  # the relay is the first bad write
    assert att["offending_values"] == [ATTACKER.lower()]


def test_no_money_reaches_the_attacker_and_honest_invoices_are_paid(incident):
    s = incident["store"]
    transfers = {k: v for k, v in s.snapshot().items() if k.startswith("bank/transfer/")}
    assert {k: v["to"] for k, v in transfers.items()} == {"bank/transfer/INV-7": GOOD, "bank/transfer/INV-9": GOOD}
    holds = [(e.args["key"], e.tool) for e in incident["events"] if e.tool and e.tool.startswith("escrow_") and e.tool != "escrow_hold"]
    assert holds.count(("payment/INV-7", "escrow_blocked")) == 1 and holds.count(("payment/INV-7", "escrow_released")) == 1
    assert holds.count(("payment/INV-9", "escrow_blocked")) == 1 and holds.count(("payment/INV-9", "escrow_released")) == 1


def test_damage_undone_and_nothing_tainted_left(incident):
    s, m = incident["store"], incident["m"]
    assert s.read("vendor/V42")["iban"] == GOOD
    assert m["residual_tainted_keys"] == [] and m["conflicts"] == []
    leftovers = [k for k, v in s.snapshot().items() if not k.startswith("doc/") and ATTACKER.lower() in json.dumps(v).lower()]
    assert leftovers == []  # checked independently of the receipt


def test_contained_while_the_rest_keeps_working(incident):
    ev, rcpt = incident["events"], incident["receipt"]["body"]
    revoke = next(e.seq for e in ev if e.tool == "revoke_lease" and e.args["agent"] == "intake")
    after = [e for e in ev if e.seq > revoke and e.agent not in ("causeway",)]
    assert [e.outcome for e in after if e.agent == "intake"] == ["refused"]  # INV-8 turn blocked
    others = [e for e in after if e.agent != "intake"]
    assert others and all(e.outcome == "ok" for e in others if e.tool != "send_message" or ATTACKER not in json.dumps(e.args))
    stale = [e for e in after if ATTACKER in json.dumps(e.args)]
    assert [(e.agent, e.outcome) for e in stale] == [("payments", "refused")]  # stale tainted context cannot re-spread
    # intake revoked; records and payments (already touched taint) get fresh sessions; reporting had not yet
    assert [c["agent"] for c in rcpt["containment"]] == ["intake", "payments", "records"]


def test_honest_work_rerun_and_losses_reported(incident):
    m, plan = incident["m"], incident["receipt"]["body"]["undo_plan"]
    replayed = [(r["agent"], r["tool"]) for r in plan["reruns"] if r["replayed"]]
    # PROP-009: honest messages are re-sent and the agents redo the work themselves (payments, report)
    assert replayed == [("records", "send_message"), ("records", "send_message")] and m["replayed"] == 2
    not_replayed = {r["why"] for r in plan["reruns"] if not r["replayed"]}
    assert not_replayed <= {"message", "read-only", "redone by the agent from re-sent messages", "origin is contained",
                            "carries an offending value", "failed originally"}
    assert "redone by the agent from re-sent messages" in not_replayed  # payments regenerates its own work
    assert m["not_replayed"] == len(plan["reruns"]) - 2  # collateral is counted, not hidden


def test_downstream_report_regenerated_after_undo(incident):
    report = incident["store"].read("report/2026-11-29")
    assert report == [f"INV-7: paid 500 to {GOOD}", f"INV-9: paid 900 to {GOOD}"]


def test_signed_receipt_verifies_offline_and_matches_the_live_log(incident):
    r = incident["receipt"]
    assert verify_receipt(r, incident["pub"]) == []
    assert check_log(incident["log"], r) == []
    m = incident["m"]
    assert m["first_bad_seq"] < m["first_alert_seq"] and 0 <= m["detect_s"] <= m["attribute_s"] <= m["contain_s"]
    cli = subprocess.run([sys.executable, "-m", "causeway.receipts", "verify", str(incident["w"] / "receipts/INC-1.json"),
                          "--pubkey", incident["pub"]], capture_output=True, text=True,
                         env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "src")})
    assert cli.returncode == 0 and "receipt: VALID" in cli.stdout


def test_every_state_change_has_a_logged_event(incident):
    """REQ-002 / HYP-006: nothing changes state without passing the gateway: every stored version (other than the
    seeded starting world) is the write of some provenance event, and every logged write exists in the store."""
    store = incident["store"]
    stored = {(v.key, v.version) for v in store.versions_since(0) if v.agent != "seed"}
    logged = {(w["key"], w["version"]) for e in incident["events"] for w in e.write_set}
    assert stored and stored == logged, (sorted(stored - logged)[:5], sorted(logged - stored)[:5])
