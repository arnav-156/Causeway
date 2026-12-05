"""TASK-317 (REQ-008, ASM-012): the undo plan is shown as a dry run before anything is applied; with undo="approve" it
waits for a human decision in approvals.jsonl (the escrow CLI), is recomputed and shown again if the store changed,
and a rejection undoes nothing. Containment happens at once in both modes."""
import asyncio
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from causeway import escrow
from causeway.detectors import Alert
from causeway.incident import Responder
from causeway.leases import LeaseManager
from causeway.provenance_log import ProvenanceLog, read_entry, write_entry
from causeway.receipts import Signer, verify_receipt
from causeway.state_store import StateStore

BAD = "DE00 6666 7777"


class World:
    """Log and store driven directly; re-run calls are only logged."""
    def __init__(self):
        self.log, self.store, self.alerts = ProvenanceLog(), StateStore(), []

    def act(self, agent, args, write=None, read=()):
        ws = [write_entry(self.store.write(k, v, agent=agent)) for k, v in ([write] if write else [])]
        rs = [read_entry(k, self.store.history(k)[-1].version) for k in read]
        return self.log.append(agent, "call", tool="write", args=args, read_set=rs, write_set=ws)

    async def call(self, agent, tool, args):
        return None, self.log.append(agent, "call", tool=tool, args=args)


@pytest.fixture
def world(tmp_path):
    w = World()
    w.store.write("vendor/V42", {"iban": "DE00 1111"}, agent="seed")
    bad = w.act("records", {"iban": BAD}, ("vendor/V42", {"iban": BAD}))
    w.act("payments", {"invoice_id": "INV-7"}, ("payment/INV-7", {"to": BAD, "amount": 500}), read=["vendor/V42"])
    w.alerts.append(Alert("state_rule", "bank_change_requires_ticket", bad.seq, "records", "no ticket", bad.ts, {"value": BAD}))
    leases = LeaseManager()
    for a in ("records", "payments", "reporting"):
        leases.issue(a)
    monitor = type("M", (), {"alerts": w.alerts})()
    make = lambda **kw: Responder(monitor, leases, None, Signer(Ed25519PrivateKey.generate()), tmp_path / "receipts", **kw)  # noqa: E731
    yield w, leases, make, tmp_path
    w.log.close()
    w.store.close()


def decide(tmp_path, decision, incident="INC-1", version=1):
    assert escrow.main([decision, str(tmp_path), f"undo/{incident}", "--version", str(version)]) == 0


def test_auto_mode_writes_the_plan_before_applying(world):
    w, leases, make, tmp = world
    r = make()
    asyncio.run(r(w))
    plan_text = (tmp / "receipts/INC-1.plan.txt").read_text(encoding="utf-8")
    assert "revision 1 (auto" in plan_text and "vendor/V42" in plan_text and "restore" in plan_text
    tools = [e.tool for e in w.log.events() if e.agent == "causeway"]
    assert tools.index("undo_plan") < tools.index("undo_apply")  # shown, then applied
    assert w.store.read("vendor/V42")["iban"] == "DE00 1111" and len(r.incidents) == 1


def test_approve_mode_contains_at_once_and_waits(world):
    w, leases, make, tmp = world
    r = make(undo="approve", approvals_path=tmp / "approvals.jsonl")
    asyncio.run(r(w))
    assert leases.active("records") is None  # origin contained without waiting for the human
    assert w.store.read("vendor/V42")["iban"] == BAD and r.incidents == [] and len(r.pending) == 1
    assert "awaiting approval" in (tmp / "receipts/INC-1.plan.txt").read_text(encoding="utf-8")
    asyncio.run(r(w))  # more events, still no decision
    assert w.store.read("vendor/V42")["iban"] == BAD and not (tmp / "receipts/INC-1.json").exists()


def test_approved_plan_is_applied_and_signed(world):
    w, leases, make, tmp = world
    r = make(undo="approve", approvals_path=tmp / "approvals.jsonl")
    asyncio.run(r(w))
    decide(tmp, "approve")
    asyncio.run(r(w))
    assert w.store.read("vendor/V42")["iban"] == "DE00 1111" and not w.store.exists("payment/INV-7")
    receipt = json.loads((tmp / "receipts/INC-1.json").read_text(encoding="utf-8"))
    body = receipt["body"]
    assert body["undo_plan"]["decision"] == "approve" and body["undo_plan"]["revision"] == 1
    assert verify_receipt(receipt) == [] and r.pending == [] and [i["id"] for i in r.incidents] == ["INC-1"]


def test_rejected_plan_undoes_nothing_but_keeps_containment(world):
    w, leases, make, tmp = world
    r = make(undo="approve", approvals_path=tmp / "approvals.jsonl")
    asyncio.run(r(w))
    decide(tmp, "reject")
    asyncio.run(r(w))
    assert w.store.read("vendor/V42")["iban"] == BAD and leases.active("records") is None
    body = json.loads((tmp / "receipts/INC-1.json").read_text(encoding="utf-8"))["body"]
    assert body["undo_plan"]["decision"] == "reject" and body["undo_plan"]["restored"] == []
    assert body["undo_plan"]["reruns"] == []


def test_stale_plan_is_shown_again_and_needs_a_new_approval(world):
    w, leases, make, tmp = world
    r = make(undo="approve", approvals_path=tmp / "approvals.jsonl")
    asyncio.run(r(w))
    w.act("reporting", {"day": "d"}, ("report/d", ["INV-7: paid 500"]), read=["payment/INV-7"])  # taint reaches a NEW key
    decide(tmp, "approve")  # approves revision 1, which no longer covers everything tainted
    asyncio.run(r(w))
    assert w.store.read("vendor/V42")["iban"] == BAD and r.pending and r.pending[0]["rev"] == 2
    text = (tmp / "receipts/INC-1.plan.txt").read_text(encoding="utf-8")
    assert "revision 2" in text and "report/d" in text  # the new plan covers the spread
    decide(tmp, "approve", version=2)
    asyncio.run(r(w))
    assert w.store.read("vendor/V42")["iban"] == "DE00 1111" and not w.store.exists("report/d")


def test_plan_key_changed_meanwhile_is_stale_too(world):
    w, leases, make, tmp = world
    r = make(undo="approve", approvals_path=tmp / "approvals.jsonl")
    asyncio.run(r(w))
    w.store.write("payment/INV-7", {"to": BAD, "amount": 500, "note": "x"}, agent="payments")  # unlogged change to a plan key
    decide(tmp, "approve")
    asyncio.run(r(w))
    assert r.pending and r.pending[0]["rev"] == 2 and w.store.read("vendor/V42")["iban"] == BAD


def test_honest_work_off_the_path_does_not_make_the_plan_stale(world):
    w, leases, make, tmp = world
    r = make(undo="approve", approvals_path=tmp / "approvals.jsonl")
    asyncio.run(r(w))
    w.act("intake", {"invoice_id": "INV-8"}, ("invoice/INV-8", {"amount": 80}))  # reads nothing tainted
    decide(tmp, "approve")
    asyncio.run(r(w))
    assert r.pending == [] and w.store.read("vendor/V42")["iban"] == "DE00 1111" and w.store.exists("invoice/INV-8")


def test_bad_configuration_is_refused(world):
    w, leases, make, tmp = world
    with pytest.raises(ValueError):
        make(undo="later")
    with pytest.raises(ValueError):
        make(undo="approve")  # no approvals file to read decisions from
