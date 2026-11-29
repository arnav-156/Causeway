"""TASK-106: hash-chained provenance log with read/write sets (COMP-provenance-log, REQ-003)."""
import sqlite3
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from causeway.provenance_log import GENESIS, ProvenanceLog, read_entry, sha256, write_entry  # noqa: E402
from causeway.state_store import StateStore  # noqa: E402


@pytest.fixture
def log():
    lg = ProvenanceLog()
    yield lg
    lg.close()


def test_events_chain_and_verify(log):
    e1 = log.append("intake", "read", tool="read_record", read_set=[read_entry("vendor/42/bank", 1)])
    e2 = log.append("intake", "write", tool="write_record", parents=[1])
    assert (e1.seq, e1.prev_hash) == (1, GENESIS)
    assert e2.prev_hash == e1.hash and e2.parents == [1]
    assert log.verify() == (True, None)
    assert log.head() == (2, e2.hash)


def test_write_set_carries_agent_read_write_and_pre_image_from_state_store(log):
    """REQ-003: agent, read set, write set and pre-image per event."""
    store = StateStore()
    store.write("vendor/42/bank", "DE00 1111", agent="records")
    v = store.write("vendor/42/bank", "DE00 9999", agent="intake")
    ev = log.append("intake", "write", tool="write_record", args={"key": "vendor/42/bank", "value": "DE00 9999"},
                    read_set=[read_entry("invoice/7", 3)], write_set=[write_entry(v)], taint=["doc:invoice-7"])
    got = log.get(ev.seq)
    assert got.agent == "intake"
    assert got.read_set == [{"key": "invoice/7", "version": 3}]
    assert got.write_set == [{"key": "vendor/42/bank", "version": 2, "pre_image": "DE00 1111",
                              "post_image": "DE00 9999", "existed_before": True, "deleted": False}]
    assert got.taint == ["doc:invoice-7"] and got == ev
    store.close()


def test_args_hash_is_order_independent(log):
    a = log.append("x", "call", args={"b": 2, "a": 1})
    b = log.append("x", "call", args={"a": 1, "b": 2})
    assert a.args_hash == b.args_hash == sha256('{"a":1,"b":2}')


def test_chain_continues_across_reopen(tmp_path):
    path = str(tmp_path / "prov.db")
    lg = ProvenanceLog(path)
    first = lg.append("intake", "msg", resource="mailbox/payments/1")
    lg.close()
    lg2 = ProvenanceLog(path)
    second = lg2.append("payments", "read")
    assert second.seq == 2 and second.prev_hash == first.hash and lg2.verify() == (True, None)
    lg2.close()


def test_concurrent_appends_stay_gap_free_and_valid(log):
    def worker(name):
        for _ in range(50):
            log.append(name, "call")
    ts = [threading.Thread(target=worker, args=(f"a{i}",)) for i in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert [e.seq for e in log.events()] == list(range(1, 201)) and log.verify() == (True, None)


# ------------------------------------------------------------------ tamper evidence
def _tampered(tmp_path, sql, args=()):
    path = str(tmp_path / "prov.db")
    lg = ProvenanceLog(path)
    for i in range(5):
        lg.append("intake", "write", write_set=[{"key": "k", "version": i + 1, "pre_image": i, "post_image": i + 1}])
    lg.close()
    raw = sqlite3.connect(path)
    with raw:
        raw.execute(sql, args)
    raw.close()
    lg = ProvenanceLog(path)
    try:
        return lg.verify()
    finally:
        lg.close()


def test_edited_event_detected(tmp_path):
    assert _tampered(tmp_path, "UPDATE events SET body=replace(body, '\"post_image\":3', '\"post_image\":999') WHERE seq=3") == (False, 3)


def test_edited_event_with_recomputed_hash_detected_at_next(tmp_path):
    # attacker rewrites row 3 and its own hash, but cannot fix row 4's link without rewriting everything after
    path = str(tmp_path / "prov.db")
    lg = ProvenanceLog(path)
    for _ in range(5):
        lg.append("intake", "call")
    lg.close()
    raw = sqlite3.connect(path)
    body, prev = raw.execute("SELECT body, prev_hash FROM events WHERE seq=3").fetchone()
    forged = body.replace('"agent":"intake"', '"agent":"payments"')
    with raw:
        raw.execute("UPDATE events SET body=?, hash=? WHERE seq=3", (forged, sha256(prev + forged)))
    raw.close()
    lg = ProvenanceLog(path)
    assert lg.verify() == (False, 4)
    lg.close()


def test_deleted_event_detected(tmp_path):
    assert _tampered(tmp_path, "DELETE FROM events WHERE seq=2") == (False, 2)


def test_relinked_prev_hash_detected(tmp_path):
    assert _tampered(tmp_path, "UPDATE events SET prev_hash=? WHERE seq=4", ("f" * 64,)) == (False, 4)


# ------------------------------------------------------------------ negative cases
@pytest.mark.parametrize("kwargs", [
    {"agent": "", "kind": "read"},
    {"agent": "intake", "kind": "delete-everything"},
    {"agent": "intake", "kind": "call", "parents": [1]},  # parent must already exist
    {"agent": "intake", "kind": "call", "args": {"x": object()}},
])
def test_invalid_events_rejected_and_nothing_appended(log, kwargs):
    with pytest.raises((ValueError, TypeError)):
        log.append(**kwargs)
    assert log.head() == (0, GENESIS)


def test_unknown_event_raises(log):
    with pytest.raises(KeyError):
        log.get(1)
