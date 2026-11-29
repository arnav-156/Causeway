"""TASK-107: leases and revocation for containment (COMP-lease-manager, REQ-010, REQ-018)."""
import asyncio
import contextlib
from pathlib import Path

import pytest

from causeway.causal_graph import CausalGraph
from causeway.leases import LeaseManager
from causeway.mcp_proxy import Gateway, Refused
from causeway.provenance_log import ProvenanceLog
from causeway.state_store import StateStore

RECORDS = {"records": (Path(__file__).parent / "servers" / "records_server.py", None)}


@pytest.fixture
def lm():
    m = LeaseManager()
    yield m
    m.close()


def test_issue_revoke_reissue(lm):
    first = lm.issue("intake")
    assert lm.active("intake") == first and lm.issue("intake") == first  # idempotent while active
    assert lm.revoke("intake", "tainted bank write") == first
    assert lm.active("intake") is None
    second = lm.issue("intake")
    assert second != first and lm.active("intake") == second
    h = lm.history("intake")
    assert [x["lease"] for x in h] == [first, second] and h[0]["reason"] == "tainted bank write"
    assert h[0]["revoked_at"] is not None and h[1]["revoked_at"] is None


def test_guard_refuses_only_contained_agent(lm):
    lm.issue("intake")
    lm.issue("payments")
    lm.guard("intake", "write_record", {})
    lm.revoke("intake", "contained")
    with pytest.raises(Refused, match="no active lease"):
        lm.guard("intake", "write_record", {})
    lm.guard("payments", "read_record", {})  # others unaffected
    with pytest.raises(Refused):
        lm.guard("never-admitted", "read_record", {})


def test_issue_and_revoke_are_audited_in_the_provenance_log():
    log = ProvenanceLog()
    m = LeaseManager(log=log)
    lease = m.issue("intake")
    m.revoke("intake", "detector: bank change without ticket")
    ev = log.events()
    assert [(e.agent, e.kind, e.tool) for e in ev] == [("causeway", "effect", "issue_lease"),
                                                      ("causeway", "effect", "revoke_lease")]
    assert ev[1].args == {"agent": "intake", "lease": lease, "reason": "detector: bank change without ticket"}
    assert log.verify() == (True, None)


def test_bad_inputs(lm):
    with pytest.raises(ValueError):
        lm.issue("")
    lm.issue("intake")
    with pytest.raises(ValueError):
        lm.revoke("intake", "")  # every containment needs a reason
    assert lm.active("intake") is not None
    assert lm.revoke("ghost", "x") is None


def test_containment_through_the_proxy(tmp_path):
    """Revoked agent is refused before any backend runs; the rest keeps working; events carry lease ids."""
    path = tmp_path / "state.db"
    StateStore(str(path)).close()
    log = ProvenanceLog()
    lm = LeaseManager(log=log)
    for a in ("intake", "payments"):
        lm.issue(a)

    async def main():
        gw = Gateway(str(path), log, RECORDS, guards=[lm.guard], lease_of=lm.active)
        async with contextlib.AsyncExitStack() as stack:
            await gw.connect(stack)
            await gw.call("intake", "write_record", {"key": "vendor/42/bank", "value": "DE00 9999"})
            lm.revoke("intake", "bank change without ticket")
            blocked, _ = await gw.call("intake", "write_record", {"key": "vendor/42/bank", "value": "DE00 6666"})
            ok, _ = await gw.call("payments", "read_record", {"key": "vendor/42/bank"})
            lm.issue("intake")
            await gw.call("intake", "write_record", {"key": "vendor/7/name", "value": "ACME"})  # unrelated new work
            return blocked, ok

    blocked, ok = asyncio.run(main())
    assert blocked.is_error and "no active lease" in blocked.content[0].text
    assert ok.content[0].text == "DE00 9999"  # REQ-018: payments unaffected
    assert StateStore(str(path)).read("vendor/42/bank") == "DE00 9999"  # blocked write never happened
    calls = [e for e in log.events() if e.agent != "causeway"]
    assert [(e.agent, e.outcome) for e in calls] == [("intake", "ok"), ("intake", "refused"), ("payments", "ok"),
                                                     ("intake", "ok")]
    l1, l2 = calls[0].lease, calls[3].lease
    assert l1 and l2 and l1 != l2 and calls[1].lease is None  # contained call ran under no lease
    # re-admitted agent is a new session: session closure from its old write does not swallow its new work
    seed = calls[0].seq
    assert calls[3].seq not in CausalGraph(log.events()).closure([seed], "session").events
