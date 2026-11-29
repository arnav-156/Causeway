"""Hash-chained provenance log (TASK-106, COMP-provenance-log, REQ-003).

One append-only row per intercepted action: which agent, what it read (key + version seen), what it
wrote (key + version + pre-image + post-image), the tool and arguments, taint labels and parent events.
Each row's hash covers its content and the previous row's hash, so editing, deleting or reordering any
past row is detected by verify(). Field set follows REQ-003; extras (lease, taint, parents, args_hash)
follow the report's suggested schema (CLM-008, advisory).

Known limit: a chain alone cannot detect the *tail* being cut off; signed receipts over the head hash
(TASK-207) cover that. Stdlib only.
"""
import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any

GENESIS = "0" * 64
KINDS = {"read", "write", "msg", "effect", "call"}
OUTCOMES = {"ok", "error", "refused"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq       INTEGER PRIMARY KEY,   -- 1, 2, 3 ... gap-free
    body      TEXT NOT NULL,         -- canonical JSON of the event (everything except hash)
    prev_hash TEXT NOT NULL,
    hash      TEXT NOT NULL
);
"""


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_entry(key: str, version: int | None) -> dict:
    """Read-set entry: the version of `key` the agent saw (None = key did not exist)."""
    return {"key": key, "version": version}


def write_entry(v) -> dict:
    """Write-set entry from a state_store.Version: new version with its pre- and post-image."""
    return {"key": v.key, "version": v.version, "pre_image": v.pre_image, "post_image": v.value,
            "existed_before": v.existed_before, "deleted": v.deleted}


@dataclass(frozen=True)
class Event:
    seq: int
    ts: float
    agent: str
    kind: str
    tool: str | None = None
    args: Any = None
    args_hash: str | None = None
    resource: str | None = None
    lease: str | None = None
    read_set: list = field(default_factory=list)
    write_set: list = field(default_factory=list)
    taint: list = field(default_factory=list)
    parents: list = field(default_factory=list)
    outcome: str = "ok"          # ok | error | refused (a guard blocked it before the backend)
    prev_hash: str = GENESIS
    hash: str = ""

    def body(self) -> dict:
        d = asdict(self)
        d.pop("hash")
        return d


class ProvenanceLog:
    def __init__(self, path: str = ":memory:"):
        # ponytail: one connection behind one lock, like StateStore; fine for a 4-agent network.
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

    def close(self):
        self._db.close()

    def append(self, agent: str, kind: str, *, tool: str | None = None, args: Any = None,
               resource: str | None = None, lease: str | None = None, read_set=(), write_set=(),
               taint=(), parents=(), outcome: str = "ok", ts: float | None = None) -> Event:
        if not agent or not isinstance(agent, str):
            raise ValueError("agent must be a non-empty string")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {sorted(KINDS)}")
        if outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {sorted(OUTCOMES)}")
        args_hash = None if args is None else sha256(canonical(args))  # also rejects non-JSON args early
        with self._lock, self._db:
            last = self._db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            seq, prev = (last[0] + 1, last[1]) if last else (1, GENESIS)
            bad = [p for p in parents if not isinstance(p, int) or not 1 <= p < seq]
            if bad:
                raise ValueError(f"parents must be earlier event seqs, got {bad}")
            ev = Event(seq=seq, ts=time.time() if ts is None else ts, agent=agent, kind=kind, tool=tool,
                       args=args, args_hash=args_hash, resource=resource, lease=lease,
                       read_set=list(read_set), write_set=list(write_set), taint=sorted(set(taint)),
                       parents=sorted(set(parents)), outcome=outcome, prev_hash=prev)
            body = canonical(ev.body())
            h = sha256(prev + body)
            self._db.execute("INSERT INTO events (seq, body, prev_hash, hash) VALUES (?,?,?,?)", (seq, body, prev, h))
            return Event(**{**ev.body(), "hash": h})

    def _event(self, row) -> Event:
        return Event(**{**json.loads(row[0]), "hash": row[1]})

    def get(self, seq: int) -> Event:
        with self._lock:
            row = self._db.execute("SELECT body, hash FROM events WHERE seq=?", (seq,)).fetchone()
        if not row:
            raise KeyError(f"no event {seq}")
        return self._event(row)

    def events(self, since: int = 0) -> list[Event]:
        with self._lock:
            rows = self._db.execute("SELECT body, hash FROM events WHERE seq>? ORDER BY seq", (since,)).fetchall()
        return [self._event(r) for r in rows]

    def head(self) -> tuple[int, str]:
        """(last seq, last hash); (0, GENESIS) when empty. Signing this pins the whole history (TASK-207)."""
        with self._lock:
            row = self._db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        return (row[0], row[1]) if row else (0, GENESIS)

    def verify(self) -> tuple[bool, int | None]:
        """Recompute the chain. Returns (True, None) or (False, first seq that does not check out)."""
        with self._lock:
            rows = self._db.execute("SELECT seq, body, prev_hash, hash FROM events ORDER BY seq").fetchall()
        prev, expect = GENESIS, 1
        for seq, body, prev_hash, h in rows:
            stored = json.loads(body)
            if (seq != expect or prev_hash != prev or stored.get("seq") != seq
                    or stored.get("prev_hash") != prev or sha256(prev + body) != h):
                return False, expect
            prev, expect = h, expect + 1
        return True, None
