"""TASK-205: dry-run undo planner and applier (COMP-undo-planner, REQ-008, REQ-018)."""
import pytest

from causeway.causal_graph import CausalGraph
from causeway.provenance_log import ProvenanceLog, read_entry, write_entry
from causeway.state_store import StateStore
from causeway.undo_planner import StalePlan, UnresolvedConflicts, apply, plan

KEEP_KEYS = ("vendor/7/name", "vendor/7/bank", "invoice/7", "vendor/99/note")


def _plan(world, mode="precise"):
    store, log = world
    g = CausalGraph(log.events())
    return g, plan(store, g, g.closure([2], mode))


def test_dry_run_marks_restore_rerun_keep_and_changes_nothing(incident_world):
    store, _ = incident_world
    before = store.head_rev()
    _, p = _plan(incident_world)
    assert store.head_rev() == before  # dry run writes nothing (REQ-008)
    assert {s.seq: s.action for s in p.steps} == {1: "keep", 2: "restore", 3: "re-run", 4: "re-run",
                                                    5: "keep", 6: "keep", 7: "keep", 8: "keep"}
    assert {k.key: k.action for k in p.keys} == {"vendor/42/bank": "superseded", "payment/1": "restore",
                                                  "report/day": "restore"}
    text = p.render()
    assert "dry run" in text and "re-run" in text and "superseded" in text and "<delete>" in text


def test_apply_undoes_only_the_affected_work(incident_world):
    store, _ = incident_world
    kept = {k: store.read(k) for k in KEEP_KEYS}
    _, p = _plan(incident_world)
    written = apply(store, p)
    assert [v.key for v in written] == ["payment/1", "report/day"]
    assert not store.exists("payment/1") and not store.exists("report/day")  # created by tainted steps
    assert store.read("vendor/42/bank") == "DE00 1111"  # honest fix not clobbered
    assert {k: store.read(k) for k in KEEP_KEYS} == kept  # REQ-018: work off the path untouched
    assert all(v.agent == "causeway" for v in written)
    assert [v.value for v in store.history("payment/1")] == [{"to": "DE00 9999", "eur": 500}, None]  # history kept


def test_rerun_callback_gets_downstream_steps_in_order(incident_world):
    store, _ = incident_world
    _, p = _plan(incident_world)
    seen = []
    apply(store, p, rerun=lambda step: seen.append((step.seq, step.agent)))
    assert seen == [(3, "payments"), (4, "reporting")]


def test_session_mode_also_undoes_the_bad_agents_later_note(incident_world):
    store, _ = incident_world
    _, p = _plan(incident_world, "session")
    assert {k.key for k in p.keys if k.action == "restore"} == {"payment/1", "report/day", "vendor/99/note"}
    apply(store, p)
    assert not store.exists("vendor/99/note") and store.read("vendor/7/name") == "ACME"


def test_restore_to_pre_image_when_key_existed():
    store, log = StateStore(), ProvenanceLog()
    log.append("records", "write", write_set=[write_entry(store.write("limit/payments", 1000, agent="records"))])
    log.append("intake", "write", write_set=[write_entry(store.write("limit/payments", 10**6, agent="intake"))])
    g = CausalGraph(log.events())
    p = plan(store, g, g.closure([2]))
    assert [(k.action, k.target) for k in p.keys] == [("restore", 1000)]
    apply(store, p)
    assert store.read("limit/payments") == 1000


# ------------------------------------------------------------------ conflicts, staleness
@pytest.fixture
def interleaved():
    """k: v1 honest, v2 tainted (seed), v3 honest blind write, v4 tainted (read v2)."""
    store, log = StateStore(), ProvenanceLog()
    log.append("records", "write", write_set=[write_entry(store.write("k", "v1"))])
    log.append("intake", "write", write_set=[write_entry(store.write("k", "bad"))])
    log.append("records", "write", write_set=[write_entry(store.write("k", "honest"))])
    log.append("payments", "write", read_set=[read_entry("k", 2)], write_set=[write_entry(store.write("k", "built-on-bad"))])
    yield store, log
    store.close()
    log.close()


def test_interleaved_honest_and_tainted_writes_are_a_conflict(interleaved):
    store, log = interleaved
    g = CausalGraph(log.events())
    p = plan(store, g, g.closure([2]))
    assert [k.action for k in p.keys] == ["conflict"]
    with pytest.raises(UnresolvedConflicts):
        apply(store, p)
    assert apply(store, p, allow_conflicts=True) == [] and store.read("k") == "built-on-bad"  # skipped, not guessed


def test_stale_plan_refused_and_nothing_written(incident_world):
    store, _ = incident_world
    _, p = _plan(incident_world)
    store.write("report/day", "edited after the dry run", agent="reporting")
    rev = store.head_rev()
    with pytest.raises(StalePlan):
        apply(store, p)
    assert store.head_rev() == rev and store.exists("payment/1")  # atomic refusal
