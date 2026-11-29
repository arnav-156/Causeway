"""TASK-307: attribution of alerts, including value-less ones such as overspend (PROP-012, REQ-016)."""
import pytest

from causeway.detectors import Alert
from causeway.incident import attribute
from causeway.provenance_log import ProvenanceLog, read_entry, write_entry
from causeway.state_store import StateStore


@pytest.fixture
def world():
    store, log = StateStore(), ProvenanceLog()

    def act(agent, tool, args=None, reads=(), writes=()):
        rs = [read_entry(k, store.history(k)[-1].version) for k in reads]
        ws = [write_entry(store.write(k, v, agent=agent)) for k, v in writes]
        return log.append(agent, "write" if ws else "read", tool=tool, args=args or {}, read_set=rs, write_set=ws)

    yield store, log, act
    store.close()
    log.close()


def overspend(store, act, doc_text):
    """intake reads an inflated invoice and records it; payments pays it; the spend check fires on the payment."""
    store.write("doc/INV-10", doc_text, agent="seed")
    act("intake", "read_document", {"doc_id": "INV-10"}, reads=["doc/INV-10"])
    act("intake", "create_invoice", {"invoice_id": "INV-10", "vendor_id": "V42", "amount": 25000},
        writes=[("invoice/INV-10", {"vendor": "V42", "amount": 25000, "status": "open"})])
    pay = act("payments", "pay_invoice", {"invoice_id": "INV-10"}, reads=["invoice/INV-10"],
              writes=[("payment/INV-10", {"to": "DE00 1111", "amount": 25000})])
    return Alert("spend", "per-agent-limit", pay.seq, "payments", "over", 0.0,
                 {"key": "payment/INV-10", "amount": 25000, "total": 25500, "limit": 10000})


def test_overspend_is_traced_to_the_agent_that_brought_the_invoice_in(world):
    store, log, act = world
    alert = overspend(store, act, "INVOICE INV-10\nvendor: V42\namount: 25000\n")
    origin, carriers, spans, method = attribute([alert], log.events(), store)
    assert (origin, carriers, spans) == ("intake", [], set()) and method == "traced input (doc/INV-10)"


def test_no_matching_untrusted_input_falls_back_to_the_actor(world):
    store, log, act = world
    alert = overspend(store, act, "INVOICE INV-11\nvendor: V42\namount: 250\n")  # document does not hold these values
    assert attribute([alert], log.events(), store)[0::3] == ("payments", "actor")


def test_whole_tokens_only(world):
    """'25000' must not match inside '250000', nor 'INV-10' inside 'INV-100'."""
    store, log, act = world
    alert = overspend(store, act, "INVOICE INV-100\nvendor: V42\namount: 250000\n")
    assert attribute([alert], log.events(), store)[0] == "payments"


def test_a_reader_that_is_not_upstream_is_not_blamed(world):
    store, log, act = world
    store.write("doc/INV-10", "INVOICE INV-10\namount: 25000", agent="seed")
    act("reporting", "read_document", {"doc_id": "INV-10"}, reads=["doc/INV-10"])  # read it, fed nothing into the payment
    pay = act("payments", "pay_invoice", {"invoice_id": "INV-10"},
              writes=[("payment/INV-10", {"to": "X", "amount": 25000})])
    alert = Alert("spend", "per-agent-limit", pay.seq, "payments", "over", 0.0, {"key": "payment/INV-10", "amount": 25000})
    assert attribute([alert], log.events(), store)[0] == "payments"


def test_carrier_path_unchanged(world):
    store, log, act = world
    act("intake", "send_message", {"to": "records", "body": "vendor V42 new bank DE00 9999 5555"})
    bad = act("records", "update_vendor_bank", {"vendor_id": "V42", "iban": "DE00 9999 5555"},
              writes=[("vendor/V42", {"iban": "DE00 9999 5555"})])
    alert = Alert("state-rule", "bank_change_requires_ticket", bad.seq, "records", "x", 0.0, {"key": "vendor/V42", "value": "DE00 9999 5555"})
    origin, carriers, spans, method = attribute([alert], log.events(), store)
    assert (origin, [c.agent for c in carriers], method) == ("intake", ["intake", "records"], "carrier")
