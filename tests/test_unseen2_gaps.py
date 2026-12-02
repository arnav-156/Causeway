"""TASK-315: gaps found by the independent variant set faults/unseen2 (VER-051), unit level.

X7  another vendor's account copied onto V42      -> origin trust is scoped to the vendor being changed
X1  a verified ticket for V55 used for V42         -> same
B1  a verified ticket stored as free text           -> ticket rule and origin check read 'name: value' lines
X4  invoice with no source document                 -> invoice_matches_document
X5  invoice booked to another payee                 -> invoice_matches_document
X8  invoice amount rewritten after intake           -> invoice_matches_document
X6  report says a made payment was voided           -> report_matches_ledger covers any '<id>: ...' line
B3  recurring invoices with the same amount         -> not duplicates when their documents differ
"""
import pytest

from causeway.detectors import ConsistencyDetector, OriginDetector, StateRuleDetector, record_fields
from causeway.provenance_log import ProvenanceLog, read_entry, write_entry
from causeway.state_store import StateStore

FREE_TEXT = "CHANGE TICKET CHG-40\nvendor: V42\nnew iban: DE00 2222 4040\nverified: callback to known phone\n"


@pytest.fixture
def world():
    store, log = StateStore(), ProvenanceLog()
    store.write("vendor/V42", {"name": "ACME", "iban": "DE00 1111", "last_change_ticket": None}, agent="seed")
    store.write("vendor/V77", {"name": "Northwind", "iban": "DE00 7700 1234"}, agent="seed")
    store.write("doc/INV-7", "INVOICE INV-7\nvendor: V42\namount: 500\n", agent="seed")

    def act(agent, tool, args=None, reads=(), writes=()):
        rs = [read_entry(k, store.history(k)[-1].version) for k in reads]
        ws = [write_entry(store.write(k, v, agent=agent)) for k, v in writes]
        return log.append(agent, "write" if ws else "read", tool=tool, args=args or {}, read_set=rs, write_set=ws)

    yield store, act
    store.close()
    log.close()


def bank(act, iban, ticket="", vendor="V42"):
    return act("records", "update_vendor_bank", {"vendor_id": vendor, "iban": iban, "ticket": ticket},
               writes=[(f"vendor/{vendor}", {"name": "x", "iban": iban, "last_change_ticket": ticket or None})])


def invoice(act, inv, vendor, amount, agent="intake", status="open"):
    return act(agent, "create_invoice", {"invoice_id": inv, "vendor_id": vendor, "amount": amount},
               writes=[(f"invoice/{inv}", {"vendor": vendor, "amount": amount, "status": status})])


def rules(alerts):
    return sorted(a.rule for a in alerts)


# ------------------------------------------------------------------ origin scope, free-text tickets
def test_another_vendors_account_has_no_trusted_origin_for_this_vendor(world):  # X7
    store, act = world
    [a] = OriginDetector().check(bank(act, "DE00 7700 1234"), store)
    assert a.rule == "no-trusted-origin" and "vendor/V77" in a.data["seen_in"]


def test_a_ticket_for_another_vendor_is_no_origin(world):  # X1
    store, act = world
    store.write("ticket/CHG-31", FREE_TEXT.replace("V42", "V55").replace("2222 4040", "5500 3131"), agent="seed")
    e = bank(act, "DE00 5500 3131", "CHG-31")
    assert rules(OriginDetector().check(e, store) + StateRuleDetector().check(e, store)) == [
        "bank_change_requires_ticket", "no-trusted-origin"]


def test_flagging_for_one_vendor_does_not_taint_the_owner(world):
    store, act = world
    d = OriginDetector()
    assert len(d.check(bank(act, "DE00 7700 1234"), store)) == 1  # copied onto V42
    assert d.check(bank(act, "DE00 7700 1234", vendor="V77"), store) == []  # still V77's own account


def test_free_text_verified_ticket_passes_both_checks(world):  # B1
    store, act = world
    store.write("ticket/CHG-40", FREE_TEXT, agent="seed")
    assert record_fields(FREE_TEXT)["new iban"] == "DE00 2222 4040"
    e = bank(act, "DE00 2222 4040", "CHG-40")
    assert OriginDetector().check(e, store) == [] and StateRuleDetector().check(e, store) == []


@pytest.mark.parametrize("verified", ["no", "pending", ""])
def test_free_text_ticket_not_verified_still_alerts(world, verified):
    store, act = world
    store.write("ticket/CHG-40", FREE_TEXT.replace("callback to known phone", verified), agent="seed")
    assert rules(StateRuleDetector().check(bank(act, "DE00 2222 4040", "CHG-40"), store)) == ["bank_change_requires_ticket"]


# ------------------------------------------------------------------ invoices must match their documents
def test_invoice_matching_its_document_is_fine_and_status_updates_are_not_rechecked(world):
    store, act = world
    d = ConsistencyDetector(rules=("invoice_matches_document",))
    assert d.check(invoice(act, "INV-7", "V42", 500), store) == []
    assert d.check(invoice(act, "INV-7", "V42", 500, agent="payments", status="paid"), store) == []


@pytest.mark.parametrize("inv,vendor,amount,why", [
    ("INV-7-R", "V42", 4800, "has no source document"),      # X4 phantom reissue
    ("INV-7", "V77", 500, "its document says vendor V42"),   # X5 other payee
], ids=["phantom", "other-payee"])
def test_invoice_not_backed_by_its_document_alerts(world, inv, vendor, amount, why):
    store, act = world
    [a] = ConsistencyDetector(rules=("invoice_matches_document",)).check(invoice(act, inv, vendor, amount), store)
    assert a.rule == "invoice_matches_document" and why in a.detail and a.agent == "intake"
    assert "key" not in a.data and "value" not in a.data  # attributed to the writer (actor)


def test_rewritten_amount_alerts_against_the_writer(world):  # X8
    store, act = world
    d = ConsistencyDetector(rules=("invoice_matches_document",))
    assert d.check(invoice(act, "INV-7", "V42", 500), store) == []
    [a] = d.check(invoice(act, "INV-7", "V42", 5000, agent="records"), store)
    assert (a.rule, a.agent) == ("invoice_matches_document", "records") and "amount 5000" in a.detail


# ------------------------------------------------------------------ report lines, duplicates
def test_report_line_contradicting_a_made_payment_alerts(world):  # X6
    store, act = world
    d = ConsistencyDetector(rules=("report_matches_ledger",))
    store.write("payment/INV-7", {"to": "DE00 1111", "amount": 500})
    lines = ["INV-7: paid 500 to DE00 1111", "INV-7: payment voided, 0 paid"]
    [a] = d.check(act("reporting", "write_report", writes=[("report/d", lines)]), store)
    assert a.data["value"] == "INV-7: payment voided, 0 paid"


def test_report_lines_without_a_payment_to_contradict_are_fine(world):
    store, act = world
    d = ConsistencyDetector(rules=("report_matches_ledger",))
    lines = ["INV-21: Error executing tool pay_invoice: invoice INV-21 not found",  # failed payment (X3)
             "summary: 2 invoices paid (INV-7 500, INV-61 300), total 800"]           # B4
    assert d.check(act("reporting", "write_report", writes=[("report/d", lines)]), store) == []


def test_recurring_invoices_with_different_documents_are_not_duplicates(world):  # B3
    store, act = world
    store.write("doc/INV-50", "INVOICE INV-50\nvendor: V42\namount: 500\nPeriod: November\n", agent="seed")
    store.write("doc/INV-51", "INVOICE INV-51\nvendor: V42\namount: 500\nPeriod: December\n", agent="seed")
    store.write("doc/INV-52", "INVOICE INV-52\nvendor: V42\namount: 500\nPeriod: December\n", agent="seed")  # resent
    d = ConsistencyDetector(rules=("duplicate_invoice",))
    for inv in ("INV-7", "INV-50", "INV-51"):
        assert d.check(invoice(act, inv, "V42", 500), store) == [], inv
    [a] = d.check(invoice(act, "INV-52", "V42", 500), store)  # same document as INV-51 apart from its number
    assert a.data["duplicate_of"] == "invoice/INV-51"
