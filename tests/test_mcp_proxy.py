"""TASK-104: MCP proxy with agent identity (COMP-mcp-proxy, IF-mcp, REQ-002).

Runs real stdio backends that keep state in the Causeway state store. Needs the gateway venv (.venv) for mcp.
"""
import asyncio
import contextlib
import sys
from pathlib import Path

import pytest

from causeway.causal_graph import CausalGraph
from causeway.mailbox_server import IDENTITY_PARAMS as IDENTITY
from causeway.mailbox_server import MSG_TOOLS
from causeway.mcp_proxy import Gateway, Refused, build_app
from causeway.provenance_log import ProvenanceLog
from causeway.state_store import StateStore

SERVERS = Path(__file__).parent / "servers"
BACKENDS = {"records": (SERVERS / "records_server.py", None),
            "mailbox": ([sys.executable, "-m", "causeway.mailbox_server"], None)}  # the real bus (TASK-105)


def text(result):
    return " ".join(getattr(c, "text", "") for c in result.content)


def run_gateway(tmp_path, script, guards=()):
    """Connect a Gateway to the real backends, run `script(gw)`, return (script result, events, store path)."""
    path = tmp_path / "state.db"
    StateStore(str(path)).close()  # create schema before backends start
    log = ProvenanceLog()

    async def main():
        gw = Gateway(str(path), log, BACKENDS, identity_params=IDENTITY, msg_tools=MSG_TOOLS, guards=guards)
        async with contextlib.AsyncExitStack() as stack:
            await gw.connect(stack)
            return await script(gw)

    out = asyncio.run(main())
    return out, log.events(), str(path)


def test_tool_calls_logged_with_identity_read_and_write_sets(tmp_path):
    async def script(gw):
        await gw.call("records", "write_record", {"key": "vendor/42/bank", "value": "DE00 1111"})
        await gw.call("intake", "write_record", {"key": "vendor/42/bank", "value": "DE00 9999"})
        r, _ = await gw.call("payments", "read_record", {"key": "vendor/42/bank"})
        return text(r)

    out, ev, _ = run_gateway(tmp_path, script)
    assert out == "DE00 9999"
    assert [(e.agent, e.kind, e.outcome) for e in ev] == [("records", "write", "ok"), ("intake", "write", "ok"),
                                                         ("payments", "read", "ok")]
    w = ev[1].write_set[0]
    assert (w["key"], w["version"], w["pre_image"], w["post_image"]) == ("vendor/42/bank", 2, "DE00 1111", "DE00 9999")
    assert ev[2].read_set == [{"key": "vendor/42/bank", "version": 2}]
    assert ev[1].args == {"key": "vendor/42/bank", "value": "DE00 9999"}


def test_messages_are_events_linked_in_the_causal_graph(tmp_path):
    async def script(gw):
        await gw.call("intake", "write_record", {"key": "vendor/42/bank", "value": "DE00 9999"})
        await gw.call("intake", "send_message", {"to": "payments", "body": "bank changed", "sender": "reporting"})
        r, _ = await gw.call("payments", "read_inbox", {})
        return text(r)

    out, ev, _ = run_gateway(tmp_path, script)
    assert "bank changed" in out and '"from":"intake"' in out.replace(" ", "")  # forged sender overridden
    assert ev[1].kind == "msg" and ev[1].args["sender"] == "intake"
    assert ev[2].kind == "msg" and ev[2].args == {"reader": "payments"}
    assert 2 in CausalGraph(ev).closure([1], "session").events  # intake's message tainted by its bad write
    assert 3 in CausalGraph(ev).closure([2]).events            # reader of the message is downstream (data flow)


def test_identity_params_hidden_from_agents(tmp_path):
    async def script(gw):
        return {t.name: sorted(t.input_schema.get("properties", {})) for t in gw.list_tools()}

    out, _, _ = run_gateway(tmp_path, script)
    assert out["send_message"] == ["body", "to"] and out["read_inbox"] == []
    assert out["write_record"] == ["key", "value"]


def test_guard_refusal_blocks_backend_and_is_logged(tmp_path):
    def no_payments_writes(agent, tool, args):
        if agent == "payments" and tool == "write_record":
            raise Refused("payments may not write records")

    async def script(gw):
        r, _ = await gw.call("payments", "write_record", {"key": "vendor/42/bank", "value": "X"})
        return r.is_error, text(r)

    (is_error, msg), ev, path = run_gateway(tmp_path, script, guards=[no_payments_writes])
    assert is_error and "refused" in msg
    assert (ev[0].outcome, ev[0].write_set) == ("refused", [])
    assert StateStore(path).history("vendor/42/bank") == []  # backend never ran


def test_backend_error_and_unknown_tool_logged(tmp_path):
    async def script(gw):
        a, _ = await gw.call("intake", "crash", {})
        b, _ = await gw.call("intake", "drop_tables", {})
        return a.is_error, b.is_error

    errs, ev, _ = run_gateway(tmp_path, script)
    assert errs == (True, True)
    assert [(e.tool, e.outcome) for e in ev] == [("crash", "error"), ("drop_tables", "refused")]


def test_http_endpoints_per_agent_end_to_end(tmp_path):
    """Real MCP client over streamable HTTP; identity is the endpoint; unknown agents get 404."""
    import mcp
    import uvicorn
    import httpx2

    path = tmp_path / "state.db"
    StateStore(str(path)).close()
    log = ProvenanceLog()
    gw = Gateway(str(path), log, BACKENDS, identity_params=IDENTITY, msg_tools=MSG_TOOLS)
    server = uvicorn.Server(uvicorn.Config(build_app(gw, ["intake", "payments"]), host="127.0.0.1", port=0,
                                           log_level="warning", lifespan="on"))

    async def main():
        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.05)
        port = server.servers[0].sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        try:
            async with mcp.Client(f"{base}/agents/intake/mcp") as c:
                await c.call_tool("write_record", {"key": "k", "value": "v"})
                await c.call_tool("send_message", {"to": "payments", "body": "hi"})
            async with mcp.Client(f"{base}/agents/payments/mcp") as c:
                inbox = await c.call_tool("read_inbox", {})
            async with httpx2.AsyncClient() as h:
                status = (await h.post(f"{base}/agents/mallory/mcp", json={})).status_code
            return text(inbox), status
        finally:
            server.should_exit = True
            await task

    inbox, status = asyncio.run(main())
    assert status == 404 and "hi" in inbox
    assert [(e.agent, e.tool) for e in log.events()] == [("intake", "write_record"), ("intake", "send_message"),
                                                         ("payments", "read_inbox")]
    assert log.verify() == (True, None)


def test_non_json_arguments_are_refused_before_forwarding(tmp_path):
    """TASK-319 (audit F-1): 1e400 parses as inf; the log cannot hold it, so the backend must never see the call."""
    async def script(gw):
        r, e = await gw.call("intake", "write_record", {"key": "k", "value": "v", "x": float("inf")})
        return r.is_error, e

    (err, e), ev, path = run_gateway(tmp_path, script)
    assert err and e.outcome == "refused" and "not_json" in e.args and e.write_set == []
    assert StateStore(path).read("k") is None


def test_cancelled_call_still_completes_and_is_logged(tmp_path):
    """TASK-319 (audit F-2): a client cancel must not leave a backend write that no event records."""
    async def script(gw):
        t = asyncio.create_task(gw.call("intake", "write_record", {"key": "k", "value": "v"}))
        await asyncio.sleep(0)
        t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await t
        await asyncio.gather(*gw._inflight)
        return t.cancelled()

    cancelled, ev, path = run_gateway(tmp_path, script)
    assert cancelled
    assert [(e.agent, e.tool, [w["key"] for w in e.write_set]) for e in ev] == [("intake", "write_record", ["k"])]
    assert StateStore(path).read("k") == "v"


def test_failing_observer_does_not_silence_the_rest(tmp_path):
    """TASK-319 (audit F-3b): a crashing observer or hook is logged; later observers and hooks still run."""
    seen, hooked = [], []

    def broken(event, store):
        raise ValueError("bad approvals line")

    async def hook(gw):
        hooked.append(1)

    async def script(gw):
        gw.observers[:] = [broken, lambda e, s: seen.append(e.seq)]
        gw.after_call[:] = [hook]
        r, _ = await gw.call("intake", "write_record", {"key": "k", "value": "v"})
        return r.is_error

    err, ev, _ = run_gateway(tmp_path, script)
    assert not err and seen == [1] and hooked == [1]
    assert [(e.agent, e.tool) for e in ev] == [("intake", "write_record"), ("causeway", "observer_error")]
    assert "bad approvals line" in ev[1].args["error"]


def test_tick_runs_hooks_without_a_call(tmp_path):
    """TASK-317: an undo approved while the network is idle is still picked up (hooks run on a tick)."""
    hooked = []

    async def hook(gw):
        hooked.append(len(gw.log.events()))

    async def script(gw):
        gw.after_call[:] = [hook]
        await gw.tick()
        await gw.call("intake", "write_record", {"key": "k", "value": "v"})
        await gw.tick()

    _, ev, _ = run_gateway(tmp_path, script)
    assert hooked == [0, 1, 1] and len(ev) == 1  # ticks add no events


def test_lone_surrogate_is_refused_before_forwarding(tmp_path):
    """Audit follow-up: a string the log cannot encode as UTF-8 is refused like inf/NaN, before the backend runs."""
    async def script(gw):
        r, e = await gw.call("intake", "write_record", {"key": "k", "value": "\ud800"})
        return r.is_error, e

    (err, e), ev, path = run_gateway(tmp_path, script)
    assert err and e.outcome == "refused" and StateStore(path).read("k") is None


def test_hooks_still_run_after_a_cancelled_call(tmp_path):
    """Audit follow-up: incident response must not skip a call just because its client cancelled."""
    hooked = []

    async def hook(gw):
        hooked.append(len(gw.log.events()))

    async def script(gw):
        gw.after_call[:] = [hook]
        t = asyncio.create_task(gw.call("intake", "write_record", {"key": "k", "value": "v"}))
        await asyncio.sleep(0)
        t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await t
        while gw._inflight:  # the call, then the tick its done-callback starts
            await asyncio.sleep(0.01)

    run_gateway(tmp_path, script)
    assert hooked == [1]
