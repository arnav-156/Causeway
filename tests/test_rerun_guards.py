"""ASM-014 (found in the live F3 drill): the re-run must not rewrite work about a record a value-less alert flagged,
and must not replay writes onto a key the undo left alone (conflict), which used to duplicate report lines."""
import asyncio

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from causeway.detectors import Alert
from causeway.incident import Responder
from causeway.leases import LeaseManager
from causeway.provenance_log import ProvenanceLog, read_entry, write_entry
from causeway.receipts import Signer
from causeway.state_store import StateStore


class FakeGateway:
    """Log and store only; a re-run call is logged, nothing is executed."""
    def __init__(self):
        self.log, self.store = ProvenanceLog(), StateStore()

    def act(self, agent, args, write=None, read=()):
        ws = [write_entry(self.store.write(k, v, agent=agent)) for k, v in ([write] if write else [])]
        return self.log.append(agent, "call", tool="write", args=args, read_set=[read_entry(*r) for r in read], write_set=ws)

    async def call(self, agent, tool, args):
        return None, self.log.append(agent, "call", tool=tool, args=args)


def respond(gw, alerts, tmp_path):
    r = Responder(None, LeaseManager(), None, Signer(Ed25519PrivateKey.generate()), tmp_path)
    return {x["seq"]: x for x in asyncio.run(r.respond(gw, alerts))["receipt"]["body"]["undo_plan"]["reruns"]}


def test_work_about_the_overspent_record_is_not_rewritten(tmp_path):
    gw = FakeGateway()
    pay = gw.act("payments", {"invoice_id": "INV-10"}, ("payment/INV-10", {"amount": 25000}))
    about = gw.act("reporting", {"text": "INV-10: paid 25000"}, ("report/d", ["INV-10: paid 25000"]), [("payment/INV-10", 1)])
    other = gw.act("reporting", {"text": "INV-100: paid 5"}, ("report/e", ["INV-100: paid 5"]), [("payment/INV-10", 1)])
    alert = Alert("spend", "per-agent-limit", pay.seq, "payments", "over limit", pay.ts, {"key": "payment/INV-10", "amount": 25000})
    reruns = respond(gw, [alert], tmp_path)
    assert reruns[about.seq]["why"] == "about a record the incident flagged" and not reruns[about.seq]["replayed"]
    assert reruns[other.seq]["replayed"]  # whole-token match: INV-100 is a different record


def test_no_replay_onto_a_key_left_in_conflict(tmp_path):
    gw = FakeGateway()
    bad = gw.act("intake", {"text": "evil-value-x"}, ("note/1", "evil-value-x"))
    b1 = gw.act("reporting", {"text": "line b"}, ("report/d", ["line b"]), [("note/1", 1)])
    gw.act("records", {"text": "line h"}, ("report/d", ["line b", "line h"]))  # honest write in between
    b2 = gw.act("reporting", {"text": "line b2"}, ("report/d", ["line b", "line h", "line b2"]))
    alert = Alert("taint", "untrusted-argument", bad.seq, "intake", "x", bad.ts, {"value": "evil-value-x"})
    reruns = respond(gw, [alert], tmp_path)
    assert gw.store.read("report/d") == ["line b", "line h", "line b2"]  # conflict: left for a human, not guessed
    for e in (b1, b2):
        assert not reruns[e.seq]["replayed"] and reruns[e.seq]["why"].startswith("its key was not restored")
