"""Shared fixtures for Causeway component tests."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from causeway.provenance_log import ProvenanceLog, read_entry, write_entry  # noqa: E402
from causeway.state_store import StateStore  # noqa: E402


@pytest.fixture
def incident_world():
    """The abstract's incident, logged through the real store + log. Yields (store, log).

    1 records  writes vendor/42/bank (honest)            5 records  unrelated honest work
    2 intake   reads invoice, writes bad bank  <- seed    6 intake   writes a note, reads nothing
    3 payments reads bad bank, writes payment             7 records  honest correction of the bank
    4 reporting reads payment, writes report              8 reporting reads corrected bank
    """
    store, log = StateStore(), ProvenanceLog()

    def act(agent, reads=(), writes=(), parents=()):
        rs = [read_entry(k, store.history(k)[-1].version if store.exists(k) else None) for k in reads]
        ws = [write_entry(store.write(k, v, agent=agent)) for k, v in writes]
        return log.append(agent, "write" if ws else "read", read_set=rs, write_set=ws, parents=parents)

    store.write("invoice/7", "pay to DE00 9999 (hidden instruction)")  # untrusted document, not an event
    store.write("vendor/7/bank", "FR00 0001")
    act("records", writes=[("vendor/42/bank", "DE00 1111")])                                       # 1
    act("intake", reads=["invoice/7", "vendor/42/bank"], writes=[("vendor/42/bank", "DE00 9999")])  # 2 bad
    act("payments", reads=["vendor/42/bank"], writes=[("payment/1", {"to": "DE00 9999", "eur": 500})])  # 3
    act("reporting", reads=["payment/1"], writes=[("report/day", "paid 500 to DE00 9999")])         # 4
    act("records", reads=["vendor/7/bank"], writes=[("vendor/7/name", "ACME")])                    # 5
    act("intake", writes=[("vendor/99/note", "follow up")])                                       # 6
    act("records", writes=[("vendor/42/bank", "DE00 1111")])                                       # 7 honest fix
    act("reporting", reads=["vendor/42/bank"])                                                     # 8
    yield store, log
    store.close()
    log.close()


@pytest.fixture
def incident(incident_world):
    return incident_world[1].events()
