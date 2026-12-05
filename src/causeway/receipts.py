"""Signed incident receipts, verifiable offline (TASK-207, COMP-receipts, REQ-011).

A receipt is one JSON document: the incident (alerts, attribution, taint closures, containment, undo plan,
escrow decisions) plus every provenance event up to the log head, signed with Ed25519. Anyone holding the
receipt (and, ideally, the gateway's public key) can check offline that

  1. the signature is valid (and made by the pinned key, if one is given);
  2. the included events form an unbroken hash chain ending exactly at the signed head;
  3. every event the incident cites is inside that chain.

check_log() compares a live provenance log against a receipt: if the log was cut off or rewritten at or
below the signed head, it no longer matches. That closes the tail-truncation gap a hash chain alone leaves.

Offline CLI:  python -m causeway.receipts verify RECEIPT.json [--pubkey HEX]   (exit 0 = valid)
"""
import argparse
import json
import os
import sys
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from causeway.provenance_log import GENESIS, canonical, sha256

ALG = "ed25519"


class Signer:
    def __init__(self, key: Ed25519PrivateKey):
        self.key = key

    @classmethod
    def generate(cls):
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def load_or_create(cls, path):
        """Private key as unencrypted PEM at `path` (created with owner-only permissions). Never commit it."""
        if os.path.exists(path):
            with open(path, "rb") as f:
                return cls(serialization.load_pem_private_key(f.read(), password=None))
        s = cls.generate()
        pem = s.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption())
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
        return s

    @property
    def public_hex(self) -> str:
        return self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()

    def sign(self, body: dict) -> dict:
        return {"alg": ALG, "public_key": self.public_hex, "body": body,
                "signature": self.key.sign(canonical(body).encode("utf-8")).hex()}


def _event_row(e) -> dict:
    return {"body": e.body(), "hash": e.hash}


def build_receipt(log, signer: Signer, *, incident_id: str, alerts=(), attribution=None, closures=None,
                  containment=(), undo_plan=None, escrow=(), note: str = "") -> dict:
    """Sign the incident together with the full event chain up to the current head of `log`."""
    seq, head_hash = log.head()
    body = {
        "receipt_version": 1, "incident_id": incident_id, "created": time.time(), "note": note,
        "head": {"seq": seq, "hash": head_hash},
        "alerts": [a if isinstance(a, dict) else dict(a.__dict__) for a in alerts],
        "attribution": attribution,
        "closures": closures or {},
        "containment": list(containment),
        "undo_plan": undo_plan,
        "escrow": list(escrow),
        "events": [_event_row(e) for e in log.events()],
    }
    return signer.sign(body)


def _cited(body):
    seqs = {a["seq"] for a in body.get("alerts", [])}
    for c in (body.get("closures") or {}).values():
        seqs.update(c.get("events", []) if isinstance(c, dict) else [])
    for c in body.get("containment", []):
        if isinstance(c, dict) and "seq" in c:
            seqs.add(c["seq"])
    if isinstance(body.get("attribution"), dict) and "seq" in body["attribution"]:
        seqs.add(body["attribution"]["seq"])
    return seqs


def verify_receipt(receipt: dict, trusted_public_hex: str | None = None) -> list[str]:
    """Offline check. Returns the list of problems; empty = valid. A malformed receipt is a problem, not a crash."""
    try:
        return _verify(receipt, trusted_public_hex)
    except (AttributeError, KeyError, TypeError, ValueError) as ex:  # TASK-323: wrong shapes or types anywhere
        return [f"malformed receipt ({type(ex).__name__}: {ex})"]


def _verify(receipt, trusted_public_hex):
    problems = []
    if receipt.get("alg") != ALG:
        return [f"unsupported algorithm {receipt.get('alg')!r}"]
    body, pub = receipt.get("body", {}), receipt.get("public_key", "")
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub)).verify(
            bytes.fromhex(receipt.get("signature", "")), canonical(body).encode("utf-8"))
    except (InvalidSignature, ValueError):
        problems.append("signature invalid")
    if trusted_public_hex is not None and pub.lower() != trusted_public_hex.strip().lower():
        problems.append("signed by an untrusted key")
    prev, expect = GENESIS, 1
    for row in body.get("events", []):
        b = row["body"]
        if b.get("seq") != expect or b.get("prev_hash") != prev or sha256(prev + canonical(b)) != row["hash"]:
            problems.append(f"event chain broken at seq {expect}")
            break
        prev, expect = row["hash"], expect + 1
    head = body.get("head", {})
    if not problems and (head.get("seq") != expect - 1 or head.get("hash") != prev):
        problems.append("events do not end at the signed head")
    missing = sorted(s for s in _cited(body) if not 1 <= s < expect)
    if missing:
        problems.append(f"cited events not in the receipt: {missing}")
    return problems


def check_log(log, receipt: dict) -> list[str]:
    """Does a live log still contain, unchanged, everything the receipt signed? Empty list = yes."""
    body = receipt["body"]
    have = {e.seq: e.hash for e in log.events()}
    problems = []
    for row in body["events"]:
        s = row["body"]["seq"]
        if s not in have:
            problems.append(f"log is missing signed event {s} (cut off or deleted)")
            break
        if have[s] != row["hash"]:
            problems.append(f"log event {s} differs from the signed receipt")
            break
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description="Verify a Causeway incident receipt offline.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("receipt")
    v.add_argument("--pubkey", help="trusted gateway public key (hex); without it the key is only self-consistent")
    a = ap.parse_args(argv)
    with open(a.receipt, encoding="utf-8") as f:
        receipt = json.load(f)
    problems = verify_receipt(receipt, a.pubkey)
    body = receipt.get("body") if isinstance(receipt, dict) else None
    body = body if isinstance(body, dict) else {}
    count = lambda k: len(body[k]) if isinstance(body.get(k), list) else "?"  # noqa: E731  (malformed: still report)
    head = body.get("head") if isinstance(body.get("head"), dict) else {}
    print(f"incident {body.get('incident_id')}: {count('events')} events, head seq {head.get('seq')}, {count('alerts')} alert(s)")
    for p in problems:
        print("INVALID:", p)
    if not a.pubkey:
        print("note: no --pubkey given; signature checked against the key inside the receipt only")
    print("receipt: VALID" if not problems else "receipt: INVALID")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
