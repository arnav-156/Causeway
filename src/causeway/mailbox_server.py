"""Mailbox MCP server: the shared message bus, reachable only through the Causeway proxy
(TASK-105, COMP-message-bus, IF-bus, REQ-002, DEC-007).

Messages are ordinary state-store writes (mailbox/<to>/<n>) and inbox reads are store reads, so every
message shows up in the provenance log as write/read events and joins the same causal graph as tool calls.
`sender` and `reader` are filled in by the proxy from the agent's endpoint (IDENTITY_PARAMS); agents never
see them. Each reader has a cursor, so read_inbox returns only messages not yet delivered to it.

Run as a proxy backend: python -m causeway.mailbox_server  (needs CAUSEWAY_STATE; optional CAUSEWAY_AGENTS
= comma-separated recipients allowed).
"""
import os

IDENTITY_PARAMS = {"send_message": "sender", "read_inbox": "reader"}  # pass to Gateway(identity_params=...)
MSG_TOOLS = tuple(IDENTITY_PARAMS)                                     # pass to Gateway(msg_tools=...)
MAX_BODY = 64 * 1024
BOOKKEEPING = ("mailbox/*/cursor", "mailbox/*/count")  # sequence counters: never data, never undone, never taint


class Mailbox:
    def __init__(self, store, agents=None):
        self.store = store
        self.agents = set(agents) if agents else None  # None = any recipient

    def send_message(self, sender: str, to: str, body: str) -> str:
        if self.agents is not None and to not in self.agents:
            raise ValueError(f"unknown recipient {to!r}")
        if to == sender:
            raise ValueError("an agent cannot message itself")
        if len(body) > MAX_BODY:
            raise ValueError(f"message body over {MAX_BODY} characters")
        n = self.store.read(f"mailbox/{to}/count", 0) + 1
        self.store.write(f"mailbox/{to}/{n}", {"from": sender, "to": to, "n": n, "body": body}, agent=sender)
        self.store.write(f"mailbox/{to}/count", n, agent=sender)
        return f"mailbox/{to}/{n}"

    def read_inbox(self, reader: str) -> list[dict]:
        """New messages for `reader` since its last read (each message is delivered once)."""
        count = self.store.read(f"mailbox/{reader}/count", 0)
        seen = self.store.read(f"mailbox/{reader}/cursor", 0)
        msgs = [self.store.read(f"mailbox/{reader}/{i}") for i in range(seen + 1, count + 1)]
        msgs = [m for m in msgs if m is not None]  # messages undone by an incident are gone, not empty
        if count > seen:
            self.store.write(f"mailbox/{reader}/cursor", count, agent=reader)
        return msgs


def serve():
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    from causeway.state_store import StateStore

    agents = [a for a in os.environ.get("CAUSEWAY_AGENTS", "").split(",") if a]
    box = Mailbox(StateStore(os.environ["CAUSEWAY_STATE"], journal_reads=True), agents or None)
    server = MCPServer("mailbox")

    @server.tool()
    def send_message(sender: str, to: str, body: str) -> str:
        """Send a message to another agent."""
        try:
            return box.send_message(sender, to, body)
        except ValueError as ex:  # tell the agent why, instead of a generic crash message
            raise ToolError(str(ex)) from ex

    @server.tool()
    def read_inbox(reader: str) -> list[dict]:
        """Read messages sent to you since your last read."""
        return box.read_inbox(reader)

    server.run()


if __name__ == "__main__":
    serve()
