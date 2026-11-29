"""TASK-108 spike backend: a tiny 'records' tool server (stdio). Knows nothing about Causeway."""
from mcp.server.mcpserver import MCPServer

server = MCPServer("records")
_records: dict[str, str] = {}


@server.tool()
def read_record(key: str) -> str:
    """Read a record value ('' if missing)."""
    return _records.get(key, "")


@server.tool()
def write_record(key: str, value: str) -> str:
    """Write a record value."""
    _records[key] = value
    return "ok"


if __name__ == "__main__":
    server.run()
