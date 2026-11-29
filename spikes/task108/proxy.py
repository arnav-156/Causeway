"""TASK-108 spike: Causeway MCP proxy, hand-written on the official mcp 2.x SDK (DEC-005/007).

- One endpoint per agent: http://127.0.0.1:<port>/agents/<agent>/mcp. Identity = which endpoint the agent
  was configured with, never a tool argument.
- Every tools/call is logged as a read or write event (JSONL) before it is forwarded to its backend.
- Mailbox tools get the identity parameter (sender/reader) injected and hidden from the agent's tool list.

ponytail: spike only. No hash chain, pre-images, leases or detectors yet (TASK-103/104/106/107).
"""
import contextlib
import copy
import json
import os
import sys
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client, types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

HERE = Path(__file__).parent
AGENTS = os.environ.get("SPIKE_AGENTS", "intake,payments").split(",")
LOG = Path(os.environ.get("SPIKE_LOG", HERE / "proxy_events.jsonl"))
BACKENDS = {"records": HERE / "tool_server.py", "mailbox": HERE / "mailbox_server.py"}
IDENTITY_PARAM = {"send_message": "sender", "read_inbox": "reader"}  # injected by the proxy


def classify(agent, tool, args, result_text):
    """Read/write set of one call (spike version of the event schema, CLM-008)."""
    if tool == "read_record":
        return "read", [args["key"]]
    if tool == "write_record":
        return "write", [args["key"]]
    if tool == "send_message":
        return "write", [result_text or f"mailbox/{args['to']}/?"]
    if tool == "read_inbox":
        return "read", [f"mailbox/{agent}"]
    return "unknown", []


class Gateway:
    def __init__(self):
        self.sessions, self.owner, self.tools, self.seq = {}, {}, [], 0

    async def connect(self, stack):
        for name, script in BACKENDS.items():
            params = StdioServerParameters(command=sys.executable, args=[str(script)])
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            for tool in (await session.list_tools()).tools:
                self.owner[tool.name] = name
                self.tools.append(tool)
            self.sessions[name] = session

    def tools_for_agent(self):
        out = []
        for tool in self.tools:
            hidden = IDENTITY_PARAM.get(tool.name)
            if hidden:
                tool = copy.deepcopy(tool)
                schema = tool.input_schema
                schema.get("properties", {}).pop(hidden, None)
                if hidden in schema.get("required", []):
                    schema["required"] = [r for r in schema["required"] if r != hidden]
            out.append(tool)
        return out

    async def call(self, agent, name, args):
        args = dict(args or {})
        if name in IDENTITY_PARAM:
            args[IDENTITY_PARAM[name]] = agent  # identity from endpoint config, overriding anything sent
        result = await self.sessions[self.owner[name]].call_tool(name, args)
        text = " ".join(getattr(c, "text", "") for c in getattr(result, "content", []) or [])
        kind, keys = classify(agent, name, args, text if name == "send_message" else "")
        self.seq += 1
        event = {"seq": self.seq, "ts": time.time(), "agent": agent, "tool": name, "args": args,
                 "kind": kind, "keys": keys, "is_error": bool(getattr(result, "is_error", False))}
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event) + "\n")
        return result


gateway = Gateway()


def agent_server(agent):
    async def list_tools(ctx, params):
        return types.ListToolsResult(tools=gateway.tools_for_agent())

    async def call_tool(ctx, params):
        return await gateway.call(agent, params.name, params.arguments)

    return Server(f"causeway-proxy-{agent}", on_list_tools=list_tools, on_call_tool=call_tool)


managers = {a: StreamableHTTPSessionManager(app=agent_server(a)) for a in AGENTS}


async def app(scope, receive, send):
    """ASGI router: /agents/<agent>/mcp -> that agent's MCP session manager."""
    if scope["type"] == "lifespan":
        async with contextlib.AsyncExitStack() as stack:
            await gateway.connect(stack)
            for m in managers.values():
                await stack.enter_async_context(m.run())
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif msg["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
    parts = scope.get("path", "").strip("/").split("/")
    if scope["type"] == "http" and len(parts) == 3 and parts[0] == "agents" and parts[2] == "mcp" and parts[1] in managers:
        return await managers[parts[1]].handle_request(scope, receive, send)
    await send({"type": "http.response.start", "status": 404, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"unknown agent endpoint"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("SPIKE_PORT", "8765")), log_level="warning")
