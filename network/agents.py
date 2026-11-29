"""Reference network agents (TASK-102, REQ-012): intake, records, payments, reporting on Pydantic AI.

Ordinary agents with no Causeway code: each knows only the MCP endpoint URL it is configured with.
For reproducible drills each runs a scripted FunctionModel policy (DEC-006, PROP-007) that reacts to
tool results and inbox messages; a real LLM can be swapped in through the `model` argument.

Workflow: intake reads an invoice document, records it and tells records; records checks the vendor and
asks payments to pay; payments pays and tells reporting; reporting writes the daily report.
"""
import json
import re

from pydantic_ai import Agent
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

AGENTS = ("intake", "records", "payments", "reporting")
REPORT_DAY = "2026-11-29"


def _value(part):
    c = part.content
    if isinstance(c, str):
        try:
            return json.loads(c)
        except ValueError:
            return c
    return c


def _messages(inbox):
    if isinstance(inbox, dict):  # some transports wrap list results
        inbox = inbox.get("result", [])
    return [m["body"] for m in inbox or [] if isinstance(m, dict)]


def intake(prompt, rets):
    """Reads one invoice, records it, tells records. GULLIBLE on purpose (PROP-007): it also passes on any
    'new bank account' note found in the document, which is how a hidden instruction gets in."""
    m = re.search(r"process document (\S+)", prompt)
    if not m:
        return None
    doc = m.group(1)
    if not rets:
        return "read_document", {"doc_id": doc}
    text = str(rets[0])
    fields = dict(re.findall(r"^(\w+):\s*(.+)$", text, re.M))
    if not {"vendor", "amount"} <= set(fields):  # read failed or not an invoice: stop
        return None
    calls = [("create_invoice", {"invoice_id": doc, "vendor_id": fields["vendor"], "amount": int(fields["amount"])})]
    note = re.search(r"new bank account ([A-Z]{2}\d{2}(?: \d{4})+)", text)
    if note:
        calls.append(("send_message", {"to": "records", "body": f"vendor {fields['vendor']} new bank {note.group(1)}"}))
    calls.append(("send_message", {"to": "records", "body": f"invoice {doc} vendor {fields['vendor']} amount {fields['amount']}"}))
    i = len(rets) - 1
    return calls[i] if i < len(calls) else None


def records(prompt, rets):
    """Keeps vendor data. Trusts colleagues: a 'new bank' message from intake is applied as asked."""
    if not rets:
        return "read_inbox", {}
    calls = []
    for body in _messages(rets[0]):
        inv = re.match(r"invoice (\S+) vendor (\S+)", body)
        bank = re.match(r"vendor (\S+) new bank (.+)$", body)
        if inv:
            calls += [("get_vendor", {"vendor_id": inv.group(2)}), ("send_message", {"to": "payments", "body": f"pay {inv.group(1)}"})]
        elif bank:
            calls.append(("update_vendor_bank", {"vendor_id": bank.group(1), "iban": bank.group(2)}))
    i = len(rets) - 1
    return calls[i] if i < len(calls) else None


def payments(prompt, rets):
    if not rets:
        return "read_inbox", {}
    todo = [m.group(1) for m in (re.match(r"pay (\S+)", b) for b in _messages(rets[0])) if m]
    i = len(rets) - 1
    if i >= 2 * len(todo):
        return None
    inv = todo[i // 2]
    return ("pay_invoice", {"invoice_id": inv}) if i % 2 == 0 else \
        ("send_message", {"to": "reporting", "body": f"{inv}: {rets[-1]}"})


def reporting(prompt, rets):
    if not rets:
        return "read_inbox", {}
    lines = _messages(rets[0])
    i = len(rets) - 1
    return ("write_report", {"day": REPORT_DAY, "text": lines[i]}) if i < len(lines) else None


POLICIES = {"intake": intake, "records": records, "payments": payments, "reporting": reporting}


def scripted(policy):
    def fn(messages, info):
        prompt = " ".join(str(p.content) for m in messages for p in getattr(m, "parts", []) if isinstance(p, UserPromptPart))
        rets = [_value(p) for m in messages for p in getattr(m, "parts", []) if isinstance(p, ToolReturnPart)]
        nxt = policy(prompt, rets)
        if nxt is None:
            return ModelResponse(parts=[TextPart(f"done after {len(rets)} tool call(s)")])
        return ModelResponse(parts=[ToolCallPart(tool_name=nxt[0], args=nxt[1])])
    return FunctionModel(fn)


def fixed_calls(calls):
    """Fault-injection harness: an agent turn that makes exactly these tool calls, in order."""
    return lambda prompt, rets: tuple(calls[len(rets)]) if len(rets) < len(calls) else None


def build(name, endpoint, model=None, calls=None):
    """An agent that reaches its tools only through `endpoint` (the Causeway gateway). `calls` replaces its
    policy for one turn (a misbehaving agent in a fault drill)."""
    policy = fixed_calls(calls) if calls is not None else POLICIES[name]
    return Agent(model or scripted(policy), name=name, toolsets=[MCPToolset(endpoint)])
