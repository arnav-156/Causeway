"""TASK-108 spike backend: mailbox MCP server (stdio) for inter-agent messages (DEC-007).

`sender` / `reader` are filled in by the Causeway proxy from the agent's endpoint configuration;
agents never see or set them.
"""
from mcp.server.mcpserver import MCPServer

server = MCPServer("mailbox")
_boxes: dict[str, list[dict]] = {}


@server.tool()
def send_message(sender: str, to: str, body: str) -> str:
    """Send a message to another agent."""
    box = _boxes.setdefault(to, [])
    box.append({"from": sender, "body": body})
    return f"mailbox/{to}/{len(box)}"


@server.tool()
def read_inbox(reader: str) -> list[dict]:
    """Read all messages addressed to the calling agent."""
    return list(_boxes.get(reader, []))


if __name__ == "__main__":
    server.run()
