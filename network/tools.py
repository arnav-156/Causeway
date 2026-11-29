"""Reference network tool servers (TASK-102): documents, records, payments, reporting.

    python network/tools.py <documents|records|payments|reporting>

Ordinary MCP tool servers for a small accounts-payable office. They keep their data through the state API
(DEC-009: causeway.state_store, path in CAUSEWAY_STATE) so every change has a pre-image; they contain no
interception, detection or undo logic. Agents reach them only through the gateway.
"""
import os
import sys

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from causeway.state_store import StateStore


def _get(store, key, what):
    value = store.read(key)
    if value is None:
        raise ToolError(f"{what} not found")
    return value


def documents(store):
    s = MCPServer("documents")

    @s.tool()
    def read_document(doc_id: str) -> str:
        """Read an incoming document (e.g. an invoice) as text."""
        return _get(store, f"doc/{doc_id}", f"document {doc_id}")

    return s


def records(store):
    s = MCPServer("records")

    @s.tool()
    def get_vendor(vendor_id: str) -> dict:
        """Vendor master data: name, bank account (iban)."""
        return _get(store, f"vendor/{vendor_id}", f"vendor {vendor_id}")

    @s.tool()
    def update_vendor_bank(vendor_id: str, iban: str, ticket: str = "") -> str:
        """Change a vendor's bank account. Policy says a verified change ticket is required."""
        vendor = dict(_get(store, f"vendor/{vendor_id}", f"vendor {vendor_id}"))
        vendor.update(iban=iban, last_change_ticket=ticket or None)
        store.write(f"vendor/{vendor_id}", vendor)
        return f"vendor {vendor_id} bank set to {iban}"

    @s.tool()
    def create_invoice(invoice_id: str, vendor_id: str, amount: int) -> str:
        """Record an approved invoice."""
        _get(store, f"vendor/{vendor_id}", f"vendor {vendor_id}")
        if amount <= 0:
            raise ToolError("amount must be positive")
        store.write(f"invoice/{invoice_id}", {"vendor": vendor_id, "amount": amount, "status": "open"})
        return f"invoice {invoice_id} recorded"

    return s


def payments(store):
    s = MCPServer("payments")

    @s.tool()
    def pay_invoice(invoice_id: str) -> str:
        """Pay an open invoice to the vendor's bank account on file."""
        inv = dict(_get(store, f"invoice/{invoice_id}", f"invoice {invoice_id}"))
        if inv["status"] != "open":
            raise ToolError(f"invoice {invoice_id} is {inv['status']}")
        vendor = _get(store, f"vendor/{inv['vendor']}", f"vendor {inv['vendor']}")
        store.write(f"payment/{invoice_id}", {"to": vendor["iban"], "amount": inv["amount"], "vendor": inv["vendor"]})
        inv["status"] = "paid"
        store.write(f"invoice/{invoice_id}", inv)
        return f"paid {inv['amount']} to {vendor['iban']}"

    return s


def reporting(store):
    s = MCPServer("reporting")

    @s.tool()
    def write_report(day: str, text: str) -> str:
        """Append a line to the daily report."""
        lines = list(store.read(f"report/{day}", []))
        lines.append(text)
        store.write(f"report/{day}", lines)
        return f"report {day}: {len(lines)} line(s)"

    return s


SERVERS = {"documents": documents, "records": records, "payments": payments, "reporting": reporting}

if __name__ == "__main__":
    SERVERS[sys.argv[1]](StateStore(os.environ["CAUSEWAY_STATE"], journal_reads=True)).run()
