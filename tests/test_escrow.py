"""TASK-206: escrow of irreversible effects with automatic conditional release (COMP-escrow, REQ-009)."""
import pytest

from causeway.detectors import Alert
from causeway.escrow import Escrow
from causeway.provenance_log import ProvenanceLog, read_entry, write_entry
from causeway.state_store import StateStore


@pytest.fixture
def world():
    store, log, alerts = StateStore(), ProvenanceLog(), []
    store.write("vendor/V42", {"iban": "DE00 1111"}, agent="seed")
    esc = Escrow(log, lambda: alerts, delay_events=3)

    def act(agent, reads=(), writes=()):
        rs = [read_entry(k, store.history(k)[-1].version) for k in reads]
        ws = [write_entry(store.write(k, v, agent=agent)) for k, v in writes]
        e = log.append(agent, "write" if ws else "read", read_set=rs, write_set=ws)
        esc(e, store)  # as the Gateway observer would
        return e

    def alert(e):
        alerts.append(Alert("test", "rule", e.seq, e.agent, "x", 0.0))

    yield store, log, esc, act, alert
    store.close()
    log.close()


def idle(act, n):
    for _ in range(n):
        act("reporting")


def test_clean_payment_held_then_released_automatically(world):
    store, log, esc, act, _ = world
    pay = act("payments", reads=["vendor/V42"], writes=[("payment/INV-7", {"to": "DE00 1111", "amount": 500})])
    assert [h.state for h in esc.holds] == ["held"] and not store.exists("bank/transfer/INV-7")
    idle(act, 2)
    assert esc.holds[0].state == "held"  # not before the delay
    idle(act, 1)
    assert esc.holds[0].state == "released" and store.read("bank/transfer/INV-7") == {"to": "DE00 1111", "amount": 500}
    tools = [(e.tool, e.parents) for e in log.events() if e.agent == "causeway"]
    assert ("escrow_hold", [pay.seq]) in tools and ("escrow_released", [pay.seq]) in tools
    assert esc.tainted_released() == []


def test_payment_built_on_tainted_input_is_blocked(world):
    store, _, esc, act, alert = world
    bad = act("intake", writes=[("vendor/V42", {"iban": "DE00 9999"})])
    alert(bad)  # e.g. bank change without ticket
    act("payments", reads=["vendor/V42"], writes=[("payment/INV-7", {"to": "DE00 9999", "amount": 500})])
    idle(act, 3)
    [h] = esc.holds
    assert h.state == "blocked" and "tainted" in h.reason
    assert not store.exists("bank/transfer/INV-7")  # money never moved


def test_late_alert_inside_the_hold_window_still_blocks(world):
    store, _, esc, act, alert = world
    bad = act("intake", writes=[("vendor/V42", {"iban": "DE00 9999"})])
    act("payments", reads=["vendor/V42"], writes=[("payment/INV-7", {"to": "DE00 9999", "amount": 500})])
    act("reporting")
    alert(bad)  # detection arrives after the payment was queued, before release
    idle(act, 2)
    assert esc.holds[0].state == "blocked" and not store.exists("bank/transfer/INV-7")


def test_alert_on_the_payment_itself_blocks(world):
    store, _, esc, act, alert = world
    pay = act("intake", writes=[("payment/X", {"to": "DE00 1111", "amount": 1})])  # e.g. spend detector fired on it
    alert(pay)
    idle(act, 3)
    assert esc.holds[0].state == "blocked" and "alerted" in esc.holds[0].reason


def test_undone_or_edited_instruction_is_cancelled_not_released(world):
    store, _, esc, act, _ = world
    act("payments", writes=[("payment/INV-7", {"to": "DE00 1111", "amount": 500})])
    store.delete("payment/INV-7", agent="causeway")  # e.g. the undo planner restored it away
    idle(act, 3)
    assert esc.holds[0].state == "cancelled" and not store.exists("bank/transfer/INV-7")


def test_honest_payment_released_while_tainted_ones_blocked(world):
    """REQ-018 for effects: the honest payment goes out. Session mode is deliberately conservative: once the
    payments agent has handled tainted data, its *later* payments are held back too (zero tainted releases)."""
    store, _, esc, act, alert = world
    bad = act("intake", writes=[("vendor/V42", {"iban": "DE00 9999"})])
    alert(bad)
    act("payments", writes=[("payment/INV-8", {"to": "FR00 7", "amount": 20})])  # before touching tainted data
    act("payments", reads=["vendor/V42"], writes=[("payment/INV-7", {"to": "DE00 9999", "amount": 500})])
    act("payments", writes=[("payment/INV-9", {"to": "FR00 7", "amount": 30})])  # same agent, after taint
    idle(act, 3)
    assert [(h.key, h.state) for h in esc.holds] == [("payment/INV-8", "released"), ("payment/INV-7", "blocked"),
                                                     ("payment/INV-9", "blocked")]
    assert store.exists("bank/transfer/INV-8") and not store.exists("bank/transfer/INV-7")


def test_each_hold_decided_once_and_metric_reports_late_taint(world):
    store, log, esc, act, alert = world
    src = act("intake", writes=[("vendor/V42", {"iban": "DE00 9999"})])
    act("payments", reads=["vendor/V42"], writes=[("payment/INV-7", {"to": "DE00 9999", "amount": 500})])
    idle(act, 3)
    assert esc.holds[0].state == "released"
    alert(src)  # detection only after release: escrow cannot help, the metric must say so honestly
    idle(act, 3)
    assert [e.tool for e in log.events()].count("escrow_released") == 1
    assert [h.key for h in esc.tainted_released()] == ["payment/INV-7"]
