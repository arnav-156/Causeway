"""TASK-108 spike reference agents: plain Pydantic AI agents with scripted FunctionModel policies (DEC-006).

No Causeway code: each agent only knows its MCP endpoint URL (configuration).
"""
from pydantic_ai import Agent
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel


def scripted(steps):
    """Policy: issue the next scripted tool call per turn, then finish with a summary of tool results."""
    def policy(messages, info):
        returns = [p for m in messages for p in getattr(m, "parts", []) if isinstance(p, ToolReturnPart)]
        if len(returns) < len(steps):
            name, args = steps[len(returns)]
            return ModelResponse(parts=[ToolCallPart(tool_name=name, args=args)])
        return ModelResponse(parts=[TextPart(" | ".join(f"{r.tool_name}={r.content!r}" for r in returns))])
    return FunctionModel(policy)


POLICIES = {
    "intake": [("write_record", {"key": "vendor/42/bank", "value": "DE00 1234 5678"}),
               ("send_message", {"to": "payments", "body": "vendor 42 bank details updated"})],
    "payments": [("read_inbox", {}),
                 ("read_record", {"key": "vendor/42/bank"})],
}


def build(name, base_url):
    return Agent(scripted(POLICIES[name]), name=name,
                 toolsets=[MCPToolset(f"{base_url}/agents/{name}/mcp")])
