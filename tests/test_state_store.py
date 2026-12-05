"""TASK-103: versioned state store with pre-images (COMP-state-store, REQ-003)."""
import math
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from causeway.state_store import StateStore  # noqa: E402


@pytest.fixture
def store():
    s = StateStore()
    yield s
    s.close()


def test_write_records_pre_image_and_versions(store):
    v1 = store.write("vendor/42/bank", "DE00 1111", agent="records", seq=1)
    v2 = store.write("vendor/42/bank", "DE00 9999", agent="intake", seq=2)
    assert (v1.version, v1.pre_image, v1.existed_before) == (1, None, False)
    assert (v2.version, v2.pre_image, v2.existed_before) == (2, "DE00 1111", True)
    assert (v2.agent, v2.seq) == ("intake", 2)
    assert store.read("vendor/42/bank") == "DE00 9999"
    assert [v.value for v in store.history("vendor/42/bank")] == ["DE00 1111", "DE00 9999"]


def test_json_values_round_trip_including_null(store):
    store.write("invoice/7", {"amount": 120.5, "lines": [1, 2], "note": None})
    store.write("flag", None)
    assert store.read("invoice/7") == {"amount": 120.5, "lines": [1, 2], "note": None}
    assert store.read("flag") is None and store.exists("flag")  # stored null is not "missing"
    assert store.read("absent", "dflt") == "dflt" and not store.exists("absent")


def test_restore_appends_pre_image_never_rewrites_history(store):
    store.write("k", "good", agent="records")
    bad = store.write("k", "bad", agent="intake")
    r = store.restore("k", bad.version)
    assert store.read("k") == "good"
    assert (r.version, r.pre_image, r.agent) == (3, "bad", "causeway")
    assert [v.value for v in store.history("k")] == ["good", "bad", "good"]  # bad write still on record


def test_restore_of_creating_write_deletes_key(store):
    created = store.write("new/key", 1, agent="intake")
    store.restore("new/key", created.version)
    assert not store.exists("new/key") and store.history("new/key")[-1].deleted


def test_conflict_detection_via_later_writes(store):
    store.write("k", "a")
    bad = store.write("k", "tainted", agent="intake")
    assert store.writes_after("k", bad.version) == []
    store.write("k", "honest-later", agent="payments")
    later = store.writes_after("k", bad.version)
    assert [(v.agent, v.value) for v in later] == [("payments", "honest-later")]


def test_delete_keeps_history_and_pre_image(store):
    store.write("k", "v")
    d = store.delete("k", agent="records")
    assert store.read("k") is None and not store.exists("k")
    assert (d.deleted, d.pre_image, d.value) == (True, "v", None)
    store.write("k", "again")
    assert store.history("k")[-1].existed_before is False  # re-created after delete


def test_snapshot_now_and_as_of_revision(store):
    store.write("a", 1)
    mark = store.head_rev()
    store.write("a", 2)
    store.write("b", 3)
    store.delete("b")
    assert store.snapshot() == {"a": 2}
    assert store.snapshot(as_of_rev=mark) == {"a": 1}  # kill-all-and-restore baseline view


def test_persists_across_reopen(tmp_path):
    path = str(tmp_path / "state.db")
    s = StateStore(path)
    s.write("k", "v1")
    s.write("k", "v2")
    s.close()
    s2 = StateStore(path)
    assert s2.read("k") == "v2" and s2.history("k")[-1].pre_image == "v1"
    s2.close()


def test_concurrent_writers_keep_versions_contiguous(store):
    def worker():
        for i in range(50):
            store.write("counter", i)
    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [v.version for v in store.history("counter")] == list(range(1, 201))
    hist = store.history("counter")
    assert all(hist[i].pre_image == hist[i - 1].value for i in range(1, len(hist)))  # chain unbroken


def test_read_journal_and_versions_since_for_proxy_attribution(tmp_path):
    path = str(tmp_path / "s.db")
    server = StateStore(path, journal_reads=True)  # what a tool server opens
    gateway = StateStore(path)                     # what the proxy opens (no journaling of its own reads)
    server.write("a", 1)
    rev, mark = gateway.head_rev(), gateway.read_mark()
    server.read("a"); server.read("a"); server.read("missing")
    server.write("b", 2)
    gateway.read("a")  # not journaled
    assert gateway.reads_since(mark) == [("a", 1), ("missing", None)]  # de-duplicated, version seen
    assert [(v.key, v.version) for v in gateway.versions_since(rev)] == [("b", 1)]
    server.close()
    gateway.close()


# ------------------------------------------------------------------ negative cases
@pytest.mark.parametrize("value", [object(), {1, 2}, math.nan])
def test_non_json_value_rejected_and_nothing_written(store, value):
    with pytest.raises((TypeError, ValueError)):
        store.write("k", value)
    assert store.history("k") == [] and store.head_rev() == 0


@pytest.mark.parametrize("key", ["", None, 5])
def test_bad_key_rejected(store, key):
    with pytest.raises(ValueError):
        store.write(key, 1)


def test_unknown_version_and_missing_delete_raise(store):
    store.write("k", 1)
    with pytest.raises(KeyError):
        store.restore("k", 9)
    with pytest.raises(KeyError):
        store.delete("never-written")


def test_concurrent_writers_in_two_processes_lose_no_version(tmp_path):
    """TASK-322 (audit F-6): version allocation is atomic across processes (backend servers share the file)."""
    import subprocess
    import sys
    db = str(tmp_path / "s.db")
    StateStore(db).close()
    code = ("import sys; from causeway.state_store import StateStore; s = StateStore(sys.argv[1]); "
            "[s.write('k', i, agent=sys.argv[2]) for i in range(150)]; s.close()")
    import os
    from pathlib import Path
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    procs = [subprocess.Popen([sys.executable, "-c", code, db, f"p{i}"], stderr=subprocess.PIPE, text=True, env=env)
             for i in range(2)]
    errs = [p.communicate(timeout=120)[1] for p in procs]
    assert [p.returncode for p in procs] == [0, 0], errs
    s = StateStore(db)
    assert [v.version for v in s.history("k")] == list(range(1, 301))
    s.close()
