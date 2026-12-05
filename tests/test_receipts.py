"""TASK-207: signed incident receipts verifiable offline (COMP-receipts, REQ-011)."""
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from causeway.causal_graph import CausalGraph
from causeway.detectors import Alert
from causeway.provenance_log import ProvenanceLog
from causeway.receipts import Signer, build_receipt, check_log, verify_receipt

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def receipt(incident_world):
    _, log = incident_world
    signer = Signer.generate()
    g = CausalGraph(log.events())
    both = g.both([2])
    r = build_receipt(log, signer, incident_id="INC-1",
                      alerts=[Alert("state-rule", "bank_change_requires_ticket", 2, "intake", "iban changed without ticket", 0.0)],
                      attribution={"agent": "intake", "seq": 2},
                      closures={m: {"events": list(c.events), "versions": [list(v) for v in c.versions]} for m, c in both.items()},
                      containment=[{"agent": "intake", "lease": "intake-x", "reason": "bank change without ticket"}],
                      undo_plan={"restore": ["payment/1", "report/day"], "superseded": ["vendor/42/bank"]})
    return r, signer, log


def test_valid_receipt_verifies_with_pinned_key(receipt):
    r, signer, _ = receipt
    assert verify_receipt(r, signer.public_hex) == []
    assert r["body"]["head"]["seq"] == 8 and len(r["body"]["events"]) == 8


def test_any_edit_to_the_incident_breaks_the_signature(receipt):
    r, signer, _ = receipt
    for mutate in (lambda b: b["alerts"][0].update(agent="payments"),          # blame someone else
                   lambda b: b["closures"]["precise"]["events"].remove(3),     # hide affected work
                   lambda b: b["undo_plan"]["restore"].pop()):                 # hide an undo
        t = copy.deepcopy(r)
        mutate(t["body"])
        assert "signature invalid" in verify_receipt(t, signer.public_hex)


def test_resigning_with_another_key_is_caught_by_the_pin(receipt):
    r, signer, _ = receipt
    forged = Signer.generate().sign({**r["body"], "note": "rewritten"})
    assert verify_receipt(forged) == []  # self-consistent...
    assert verify_receipt(forged, signer.public_hex) == ["signed by an untrusted key"]  # ...but not the gateway's key


def test_rewritten_event_inside_a_resigned_receipt_breaks_the_chain(receipt):
    r, _, _ = receipt
    body = copy.deepcopy(r["body"])
    body["events"][2]["body"]["agent"] = "records"  # rewrite who made the payment
    forger = Signer.generate()
    assert "event chain broken at seq 3" in verify_receipt(forger.sign(body))


def test_cited_events_must_be_in_the_receipt(receipt):
    r, signer, _ = receipt
    body = copy.deepcopy(r["body"])
    body["alerts"].append({"detector": "x", "rule": "y", "seq": 99, "agent": "a", "detail": "", "ts": 0})
    assert "cited events not in the receipt: [99]" in verify_receipt(signer.sign(body))


def test_live_log_cut_off_or_rewritten_below_the_signed_head_is_detected(receipt, tmp_path):
    r, _, log = receipt
    assert check_log(log, r) == []
    log.append("records", "call")  # growth after the receipt is fine
    assert check_log(log, r) == []
    short = ProvenanceLog()  # same history cut after event 5: a hash chain alone would still verify
    for e in log.events()[:5]:
        short.append(e.agent, e.kind, tool=e.tool, args=e.args, read_set=e.read_set, write_set=e.write_set,
                     parents=e.parents, outcome=e.outcome, ts=e.ts)
    assert short.verify() == (True, None)
    assert check_log(short, r) == ["log is missing signed event 6 (cut off or deleted)"]
    forged = ProvenanceLog()  # same length, event 2 attributed to someone else
    for e in log.events()[:8]:
        forged.append("records" if e.seq == 2 else e.agent, e.kind, read_set=e.read_set, write_set=e.write_set, ts=e.ts)
    assert check_log(forged, r)[0].startswith("log event")


def test_key_file_created_once_and_reloaded(tmp_path):
    path = tmp_path / "gateway.key"
    a = Signer.load_or_create(str(path))
    b = Signer.load_or_create(str(path))
    assert a.public_hex == b.public_hex and b"PRIVATE KEY" in path.read_bytes()


def test_offline_cli(receipt, tmp_path):
    r, signer, _ = receipt
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(r))
    t = copy.deepcopy(r)
    t["body"]["alerts"][0]["agent"] = "payments"
    bad.write_text(json.dumps(t))
    run = lambda f: subprocess.run([sys.executable, "-m", "causeway.receipts", "verify", str(f), "--pubkey", signer.public_hex],  # noqa: E731
                                   capture_output=True, text=True, env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "src")})
    ok, ko = run(good), run(bad)
    assert ok.returncode == 0 and "receipt: VALID" in ok.stdout
    assert ko.returncode == 1 and "signature invalid" in ko.stdout


@pytest.mark.parametrize("mangle", [
    lambda r: r.__setitem__("signature", 12345),                       # wrong type
    lambda r: r["body"]["events"][0].pop("body"),                      # event row without body
    lambda r: r["body"]["alerts"][0].pop("seq"),                       # alert without seq
    lambda r: r["body"].__setitem__("events", "not a list of rows"),
], ids=["signature-number", "event-no-body", "alert-no-seq", "events-string"])
def test_malformed_receipt_is_invalid_not_a_crash(receipt, mangle):
    """TASK-323 (audit F-8)."""
    r = receipt[0]
    bad = copy.deepcopy(r)
    mangle(bad)
    assert verify_receipt(bad)  # some problem reported, no exception
    assert verify_receipt(["not", "a", "receipt"])[0].startswith("malformed receipt")


def test_pinned_key_compared_case_insensitively(receipt):
    r, pub = receipt[0], receipt[1].public_hex
    assert verify_receipt(r, pub.upper()) == [] and verify_receipt(r, " " + pub + "\n") == []


def test_offline_cli_reports_malformed_receipt_without_crashing(receipt, tmp_path):
    t = copy.deepcopy(receipt[0])
    t["body"]["head"], t["body"]["events"] = 5, 7
    f = tmp_path / "mangled.json"
    f.write_text(json.dumps(t))
    out = subprocess.run([sys.executable, "-m", "causeway.receipts", "verify", str(f)], capture_output=True, text=True,
                         env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "src")})
    assert out.returncode == 1 and "receipt: INVALID" in out.stdout and "Traceback" not in out.stderr
