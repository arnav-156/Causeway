"""TASK-105: mailbox MCP server behind the proxy (COMP-message-bus, IF-bus, REQ-002)."""
import asyncio
import contextlib
import sys

import pytest

from causeway.causal_graph import CausalGraph
from causeway.mailbox_server import IDENTITY_PARAMS, MSG_TOOLS, Mailbox
from causeway.mcp_proxy import Gateway
from causeway.provenance_log import ProvenanceLog
from causeway.state_store import StateStore

AGENTS = ["intake", "records", "payments", "reporting"]


@pytest.fixture
def box():
    store = StateStore()
    yield Mailbox(store, AGENTS), store
    store.close()


def test_messages_delivered_in_order_and_once(box):
    mb, _ = box
    assert mb.send_message("intake", "payments", "first") == "mailbox/payments/1"
    mb.send_message("records", "payments", "second")
    got = mb.read_inbox("payments")
    assert [(m["from"], m["body"], m["n"]) for m in got] == [("intake", "first", 1), ("records", "second", 2)]
    assert mb.read_inbox("payments") == []  # cursor: delivered once
    mb.send_message("intake", "payments", "third")
    assert [m["body"] for m in mb.read_inbox("payments")] == ["third"]


def test_inboxes_are_isolated(box):
    mb, _ = box
    mb.send_message("intake", "payments", "for payments")
    assert mb.read_inbox("reporting") == [] and len(mb.read_inbox("payments")) == 1


def test_messages_are_versioned_store_writes(box):
    mb, store = box
    mb.send_message("intake", "payments", "hello")
    v = store.history("mailbox/payments/1")[0]
    assert (v.agent, v.value["body"], v.existed_before) == ("intake", "hello", False)


@pytest.mark.parametrize("sender,to,body,why", [
    ("intake", "mallory", "x", "unknown recipient"),
    ("intake", "intake", "x", "itself"),
    ("intake", "payments", "x" * (64 * 1024 + 1), "over"),
], ids=["unknown-recipient", "self", "oversize"])
def test_invalid_messages_rejected_and_nothing_written(box, sender, to, body, why):
    mb, store = box
    with pytest.raises(ValueError, match=why):
        mb.send_message(sender, to, body)
    assert store.head_rev() == 0


def test_bus_through_proxy_identity_and_causal_link(tmp_path):
    """Real stdio mailbox behind the Gateway: reader forged by an agent is overridden; send -> read is a causal edge."""
    path = tmp_path / "state.db"
    StateStore(str(path)).close()
    log = ProvenanceLog()

    async def main():
        gw = Gateway(str(path), log,
                     {"mailbox": ([sys.executable, "-m", "causeway.mailbox_server"], {"CAUSEWAY_AGENTS": ",".join(AGENTS)})},
                     identity_params=IDENTITY_PARAMS, msg_tools=MSG_TOOLS)
        async with contextlib.AsyncExitStack() as stack:
            await gw.connect(stack)
            await gw.call("intake", "send_message", {"to": "payments", "body": "bank changed"})
            spy, _ = await gw.call("reporting", "read_inbox", {"reader": "payments"})  # tries to read payments' inbox
            mine, _ = await gw.call("payments", "read_inbox", {})
            bad, _ = await gw.call("intake", "send_message", {"to": "mallory", "body": "x"})
            return spy, mine, bad

    spy, mine, bad = asyncio.run(main())
    text = lambda r: " ".join(getattr(c, "text", "") for c in r.content)  # noqa: E731
    assert "bank changed" not in text(spy) and "bank changed" in text(mine)
    assert bad.is_error and "unknown recipient" in text(bad)
    ev = log.events()
    assert [(e.agent, e.kind, e.outcome) for e in ev] == [("intake", "msg", "ok"), ("reporting", "msg", "ok"),
                                                         ("payments", "msg", "ok"), ("intake", "msg", "error")]
    assert ev[1].args["reader"] == "reporting"  # forged reader replaced by endpoint identity
    assert {w["key"] for w in ev[0].write_set} == {"mailbox/payments/1", "mailbox/payments/count"}
    assert ev[3].write_set == []  # rejected message left no trace in state
    assert 3 in CausalGraph(ev).closure([1]).events and 2 not in CausalGraph(ev).closure([1]).events
