"""Causeway MCP proxy with agent identity (TASK-104, COMP-mcp-proxy, IF-mcp, REQ-002; DEC-007/008/009).

- One endpoint per agent: /agents/<agent>/mcp. The endpoint IS the identity; agents cannot choose it.
- Backends are the network's MCP tool servers (stdio). They keep state in the Causeway state store,
  opened with journal_reads=True, so the proxy can attribute exactly what each call read and wrote.
- Every call (forwarded, failed or refused) becomes one provenance event: agent, tool, args, read set
  (key + version seen), write set (version + pre/post image), outcome.
- Guards run before forwarding; a guard raising Refused blocks the call (leases, detectors, escrow plug in
  here: TASK-107, TASK-201..203, TASK-206).
- Identity parameters (e.g. mailbox sender/reader) are hidden from agents and filled in from the endpoint.

ponytail: calls are serialised (one in flight) so store changes map to exactly one call; this matches the
seeded single-runner drills (PROP-007). Per-call store sessions would be needed for parallel agents.
"""
import asyncio
import contextlib
import copy
import os
import sys

from mcp import ClientSession, StdioServerParameters, stdio_client, types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

from causeway.provenance_log import read_entry, write_entry
from causeway.state_store import StateStore


class Refused(Exception):
    """Raised by a guard to block a call before it reaches a backend."""


def _result(text, error=False):
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=error)


class Gateway:
    def __init__(self, store_path, log, backends, *, identity_params=None, msg_tools=(), guards=(), lease_of=None,
                 observers=(), after_call=()):
        """backends: {name: (script_or_command_list, extra_env)}; identity_params: {tool: param};
        lease_of: agent -> current lease id (recorded on every event; e.g. LeaseManager.active);
        observers: callables(event, store) run after each event is logged (e.g. detectors.Monitor);
        after_call: async callables(gateway) run after the call, outside the lock (e.g. incident response)."""
        self.store_path, self.log = store_path, log
        self.store = StateStore(store_path)  # the proxy's own view; its reads are not journaled
        self.backends = backends
        self.identity_params = dict(identity_params or {})
        self.msg_tools = set(msg_tools)
        self.guards = list(guards)
        self.lease_of = lease_of
        self.observers = list(observers)
        self.after_call = list(after_call)
        self.sessions, self.owner, self.tools = {}, {}, []
        self._lock = asyncio.Lock()

    async def connect(self, stack: contextlib.AsyncExitStack):
        for name, (cmd, extra_env) in self.backends.items():
            argv = [sys.executable, str(cmd)] if not isinstance(cmd, (list, tuple)) else list(cmd)
            src = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # so backends can import causeway
            env = {**os.environ, **(extra_env or {}), "CAUSEWAY_STATE": str(self.store_path),
                   "PYTHONPATH": os.pathsep.join(filter(None, [src, os.environ.get("PYTHONPATH")]))}
            params = StdioServerParameters(command=argv[0], args=argv[1:], env=env)
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            for tool in (await session.list_tools()).tools:
                if tool.name in self.owner:
                    raise ValueError(f"tool {tool.name!r} offered by both {self.owner[tool.name]} and {name}")
                self.owner[tool.name] = name
                self.tools.append(tool)
            self.sessions[name] = session

    def list_tools(self):
        out = []
        for tool in self.tools:
            hidden = self.identity_params.get(tool.name)
            if hidden:
                tool = copy.deepcopy(tool)
                tool.input_schema.get("properties", {}).pop(hidden, None)
                if hidden in tool.input_schema.get("required", []):
                    tool.input_schema["required"] = [r for r in tool.input_schema["required"] if r != hidden]
            out.append(tool)
        return out

    async def call(self, agent: str, name: str, args: dict | None):
        args = dict(args or {})
        if name in self.identity_params:
            args[self.identity_params[name]] = agent  # identity from the endpoint, overriding anything sent
        async with self._lock:
            lease = self.lease_of(agent) if self.lease_of else None
            rev, mark = self.store.head_rev(), self.store.read_mark()
            outcome, result = "ok", None
            try:
                if name not in self.owner:
                    raise Refused(f"unknown tool {name!r}")
                for guard in self.guards:
                    guard(agent, name, args)
                result = await self.sessions[self.owner[name]].call_tool(name, args)
                if getattr(result, "is_error", False):
                    outcome = "error"
            except Refused as ex:
                outcome, result = "refused", _result(f"refused by Causeway: {ex}", error=True)
            except Exception as ex:  # backend crashed or transport failed: still logged
                outcome, result = "error", _result(f"backend error: {type(ex).__name__}: {ex}", error=True)
            writes = self.store.versions_since(rev)
            reads = self.store.reads_since(mark)
            kind = ("msg" if name in self.msg_tools else "write" if writes else "read" if reads else "call")
            event = self.log.append(agent, kind, tool=name, args=args, outcome=outcome, lease=lease,
                                    read_set=[read_entry(k, v) for k, v in reads],
                                    write_set=[write_entry(v) for v in writes])
            for observe in self.observers:  # detectors see each event in order, before the next call
                observe(event, self.store)
        for hook in self.after_call:  # may call back into the gateway (re-runs), so not under the lock
            await hook(self)
        return result, event


def build_app(gateway: Gateway, agents):
    """ASGI app: /agents/<agent>/mcp per agent; anything else is 404."""
    def agent_server(agent):
        async def list_tools(ctx, params):
            return types.ListToolsResult(tools=gateway.list_tools())

        async def call_tool(ctx, params):
            return (await gateway.call(agent, params.name, params.arguments))[0]

        return Server(f"causeway-{agent}", on_list_tools=list_tools, on_call_tool=call_tool)

    managers = {a: StreamableHTTPSessionManager(app=agent_server(a)) for a in agents}

    async def app(scope, receive, send):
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
        if scope["type"] == "http" and len(parts) == 3 and parts[0] == "agents" and parts[2] == "mcp" \
                and parts[1] in managers:
            return await managers[parts[1]].handle_request(scope, receive, send)
        await send({"type": "http.response.start", "status": 404, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"unknown agent endpoint"})

    return app
