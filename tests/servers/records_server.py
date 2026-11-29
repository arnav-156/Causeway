"""Test backend: a records tool server that keeps its state in the Causeway state store (DEC-009)."""
import os

from mcp.server.mcpserver import MCPServer

from causeway.state_store import StateStore

store = StateStore(os.environ["CAUSEWAY_STATE"], journal_reads=True)
server = MCPServer("records")


@server.tool()
def read_record(key: str) -> str:
    return str(store.read(key, ""))


@server.tool()
def write_record(key: str, value: str) -> str:
    store.write(key, value, agent="records-server")
    return "ok"


@server.tool()
def crash() -> str:
    raise RuntimeError("backend failure")


if __name__ == "__main__":
    server.run()
