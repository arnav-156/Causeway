"""TASK-325: the jury's hosted MCP endpoint. Token check over real HTTP, then live drills through a real MCP client:
F1 caught and traced to intake, its receipt valid and invalid once tampered, and an insider attack designed live."""
import asyncio
import json

import httpx2
import mcp
import pytest
import uvicorn

from causeway import demo_server

TOKEN = "t" * 32


def serve(script):
    server = uvicorn.Server(uvicorn.Config(demo_server.app(TOKEN), host="127.0.0.1", port=0, log_level="warning",
                                           lifespan="on"))

    async def main():
        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.05)
        try:
            return await script(f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}")
        finally:
            server.should_exit = True
            await task

    return asyncio.run(main())


def data(result):
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def test_token_is_required(monkeypatch):
    monkeypatch.delenv("CAUSEWAY_DEMO_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        demo_server.main(["--port", "1"])  # no token, no --no-auth: refuses to start

    async def script(base):
        async with httpx2.AsyncClient() as h:
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            return ((await h.get(f"{base}/health")).status_code,
                    (await h.post(f"{base}/mcp", json=body)).status_code,
                    (await h.post(f"{base}/mcp", json=body, headers={"Authorization": "Bearer wrong"})).status_code,
                    (await h.post(f"{base}/wrong/mcp", json=body)).status_code,
                    (await h.get(f"{base}/other")).status_code,
                    (await h.post(f"{base}/mcp", json=init, headers={**accept, "Authorization": f"Bearer {TOKEN}"})))

    accept = {"Accept": "application/json, text/event-stream"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    *codes, ok = serve(script)
    assert codes == [200, 401, 401, 401, 404]
    assert ok.status_code == 200 and ok.json()["result"]["serverInfo"]["name"] == "causeway"  # Bearer header works
    monkeypatch.setenv("CAUSEWAY_DEMO_TOKEN", "a/b+c=" * 5)
    with pytest.raises(SystemExit):
        demo_server.main(["--port", "1"])  # not URL-safe: refused


def test_live_drills_through_mcp(tmp_path, monkeypatch):
    monkeypatch.setattr(demo_server, "RUNS", tmp_path)

    async def script(base):
        async with mcp.Client(f"{base}/{TOKEN}/mcp") as c:
            names = {t.name for t in (await c.list_tools()).tools}
            f1 = data(await c.call_tool("run_scenario", {"scenario": "core/F1-injected-invoice"}))
            ok = data(await c.call_tool("verify_receipt", {"run_id": f1["run_id"]}))
            bad = data(await c.call_tool("verify_receipt", {"run_id": f1["run_id"], "tamper": True}))
            insider = data(await c.call_tool("try_attack", {
                "insider_agent": "records",
                "insider_calls": [["update_vendor_bank", {"vendor_id": "V42", "iban": "GB00 6666 7777"}]]}))
            refused = await c.call_tool("try_attack", {"insider_agent": "records", "insider_calls": [["rm", {}]]})
            return names, f1, ok, bad, insider, refused

    names, f1, ok, bad, insider, refused = serve(script)
    assert names == {"list_scenarios", "run_scenario", "try_attack", "verify_receipt", "compare_strategies"}
    assert f1["alerts"] and f1["attributed_to"] == "intake" and f1["attribution_correct"]
    assert not any(t["to_bad_account"] for t in f1["transfers"]) and "UNDO PLAN" in f1["undo_plan"]
    assert ok["valid"] and not bad["valid"] and bad["tampered"]
    assert insider["alerts"] and insider["attributed_to"] == "records"
    assert not any(t["to_bad_account"] for t in insider["transfers"])
    assert refused.is_error and "rm" in refused.content[0].text  # the reason reaches the client
