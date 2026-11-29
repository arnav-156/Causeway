"""Per-agent leases and revocation (TASK-107, COMP-lease-manager, REQ-010, REQ-018).

Every agent acts under one active lease. Revoking it contains the agent: the proxy's lease guard refuses
its next call before any backend runs, while every other agent keeps working. Re-admitting an agent issues
a new lease id, so the causal graph's session mode treats it as a fresh session.

Leases live in their own SQLite table (not the versioned state store) so containment actions are never
mistaken for writes by an agent's tool call. Each issue/revoke is also written to the provenance log
when one is given, so receipts (TASK-207) can show who was contained, when and why.
"""
import secrets
import sqlite3
import threading
import time

from causeway.mcp_proxy import Refused

SCHEMA = """
CREATE TABLE IF NOT EXISTS leases (
    lease_id   TEXT PRIMARY KEY,
    agent      TEXT NOT NULL,
    issued_at  REAL NOT NULL,
    revoked_at REAL,
    reason     TEXT
);
"""


class LeaseManager:
    def __init__(self, path: str = ":memory:", log=None):
        self._db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self._lock = threading.Lock()
        self.log = log
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

    def close(self):
        self._db.close()

    def _audit(self, tool, args):
        if self.log is not None:
            self.log.append("causeway", "effect", tool=tool, args=args)

    def active(self, agent: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT lease_id FROM leases WHERE agent=? AND revoked_at IS NULL", (agent,)).fetchone()
        return row[0] if row else None

    def issue(self, agent: str) -> str:
        """Give `agent` an active lease (returns the existing one if it already has one)."""
        if not agent or not isinstance(agent, str):
            raise ValueError("agent must be a non-empty string")
        with self._lock, self._db:
            row = self._db.execute("SELECT lease_id FROM leases WHERE agent=? AND revoked_at IS NULL", (agent,)).fetchone()
            if row:
                return row[0]
            lease = f"{agent}-{secrets.token_hex(4)}"
            self._db.execute("INSERT INTO leases (lease_id, agent, issued_at) VALUES (?,?,?)", (lease, agent, time.time()))
        self._audit("issue_lease", {"agent": agent, "lease": lease})
        return lease

    def revoke(self, agent: str, reason: str) -> str | None:
        """Revoke the agent's active lease. Returns the revoked lease id, or None if it had none."""
        if not reason:
            raise ValueError("a revocation needs a reason")
        with self._lock, self._db:
            row = self._db.execute("SELECT lease_id FROM leases WHERE agent=? AND revoked_at IS NULL", (agent,)).fetchone()
            if not row:
                return None
            self._db.execute("UPDATE leases SET revoked_at=?, reason=? WHERE lease_id=?", (time.time(), reason, row[0]))
        self._audit("revoke_lease", {"agent": agent, "lease": row[0], "reason": reason})
        return row[0]

    def history(self, agent: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT lease_id, issued_at, revoked_at, reason FROM leases WHERE agent=? "
                                    "ORDER BY issued_at", (agent,)).fetchall()
        return [dict(zip(("lease", "issued_at", "revoked_at", "reason"), r)) for r in rows]

    def guard(self, agent: str, tool: str, args: dict):
        """Gateway guard: refuse any call from an agent without an active lease."""
        if self.active(agent) is None:
            raise Refused(f"agent {agent!r} has no active lease (contained)")
