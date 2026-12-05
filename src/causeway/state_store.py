"""Versioned state store with pre-images (TASK-103, COMP-state-store, REQ-003).

Append-only: every write adds a version row holding the new value *and* the value it replaced (the
pre-image). Nothing is ever updated in place, so the undo planner can restore any key and detect
conflicts (a later write to the same key), the invariant detector can read current state, and the
kill-all-and-restore baseline can rebuild state as of any point.

Tool servers of the reference network keep their state here (DEC-009); agents never touch it directly.
Values must be JSON-serialisable. Stdlib only (sqlite3).
"""
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any

_MISSING = object()

SCHEMA = """
CREATE TABLE IF NOT EXISTS versions (
    rev      INTEGER PRIMARY KEY AUTOINCREMENT,   -- global order of writes across all keys
    key      TEXT    NOT NULL,
    version  INTEGER NOT NULL,                    -- 1, 2, 3 ... per key
    value    TEXT,                                -- JSON; NULL when deleted
    pre      TEXT,                                -- JSON pre-image; NULL when the key did not exist
    deleted  INTEGER NOT NULL DEFAULT 0,
    existed  INTEGER NOT NULL,                    -- did the key exist before this write?
    agent    TEXT,
    seq      INTEGER,                             -- provenance-log event seq that caused it (TASK-106)
    ts       REAL    NOT NULL,
    UNIQUE (key, version)
);
CREATE TABLE IF NOT EXISTS reads (     -- journal of tool-server reads (journal_reads=True), for read sets
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    key      TEXT    NOT NULL,
    version  INTEGER,                             -- version seen; NULL if the key did not exist
    ts       REAL    NOT NULL
);
"""


@dataclass(frozen=True)
class Version:
    rev: int
    key: str
    version: int
    value: Any          # None if deleted
    pre_image: Any      # None if the key did not exist before
    deleted: bool
    existed_before: bool
    agent: str | None
    seq: int | None
    ts: float


def _dump(value):
    return json.dumps(value, sort_keys=True, allow_nan=False)  # raises TypeError/ValueError if not JSON


def _load(text):
    return None if text is None else json.loads(text)


class StateStore:
    def __init__(self, path: str = ":memory:", *, journal_reads: bool = False):
        """journal_reads=True (tool servers) records every read() so the proxy can build read sets."""
        # ponytail: one connection behind one lock; per-key locking if write throughput ever matters.
        self._db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self._lock = threading.Lock()
        self.journal_reads = journal_reads
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

    def close(self):
        self._db.close()

    # ------------------------------------------------------------------ writes (append-only)
    def _append(self, key, value, deleted, agent, seq):
        if not isinstance(key, str) or not key:
            raise ValueError("key must be a non-empty string")
        encoded = None if deleted else _dump(value)  # validate before touching the database
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")  # TASK-322: read-then-insert is atomic across processes too
            last = self._db.execute(
                "SELECT version, value, deleted FROM versions WHERE key=? ORDER BY version DESC LIMIT 1", (key,)
            ).fetchone()
            existed = bool(last) and not last[2]
            if deleted and not existed:
                raise KeyError(f"cannot delete missing key {key!r}")
            cur = self._db.execute(
                "INSERT INTO versions (key, version, value, pre, deleted, existed, agent, seq, ts) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (key, (last[0] if last else 0) + 1, encoded, last[1] if existed else None,
                 int(deleted), int(existed), agent, seq, time.time()))
            return self._version(cur.lastrowid)

    def write(self, key: str, value: Any, *, agent: str | None = None, seq: int | None = None) -> Version:
        """Store a new value; returns the version row, whose pre_image is the value it replaced."""
        return self._append(key, value, False, agent, seq)

    def delete(self, key: str, *, agent: str | None = None, seq: int | None = None) -> Version:
        """Tombstone a key (its history and pre-image are kept)."""
        return self._append(key, None, True, agent, seq)

    def restore(self, key: str, version: int, *, agent: str = "causeway", seq: int | None = None) -> Version:
        """Undo one version: append a new version equal to that version's pre-image (deletes if it had none)."""
        v = self.get_version(key, version)
        if not v.existed_before:
            return self.delete(key, agent=agent, seq=seq) if self.exists(key) else self.history(key)[-1]
        return self.write(key, v.pre_image, agent=agent, seq=seq)

    # ------------------------------------------------------------------ reads
    def _version(self, rev):
        r = self._db.execute(
            "SELECT rev, key, version, value, pre, deleted, existed, agent, seq, ts FROM versions WHERE rev=?", (rev,)
        ).fetchone()
        return Version(r[0], r[1], r[2], _load(r[3]), _load(r[4]), bool(r[5]), bool(r[6]), r[7], r[8], r[9])

    def _rows(self, sql, args=()):
        with self._lock:
            revs = [r[0] for r in self._db.execute(sql, args).fetchall()]
            return [self._version(rev) for rev in revs]

    def read(self, key: str, default: Any = None) -> Any:
        """Current value, or `default` if the key is missing or deleted."""
        h = self._rows("SELECT rev FROM versions WHERE key=? ORDER BY version DESC LIMIT 1", (key,))
        if self.journal_reads:
            with self._lock, self._db:
                self._db.execute("INSERT INTO reads (key, version, ts) VALUES (?,?,?)",
                                 (key, h[0].version if h else None, time.time()))
        return default if not h or h[0].deleted else h[0].value

    def exists(self, key: str) -> bool:
        return self.read(key, _MISSING) is not _MISSING

    def history(self, key: str) -> list[Version]:
        return self._rows("SELECT rev FROM versions WHERE key=? ORDER BY version", (key,))

    def get_version(self, key: str, version: int) -> Version:
        h = self._rows("SELECT rev FROM versions WHERE key=? AND version=?", (key, version))
        if not h:
            raise KeyError(f"{key!r} has no version {version}")
        return h[0]

    def writes_after(self, key: str, version: int) -> list[Version]:
        """Later versions of the same key: non-empty means restoring `version` would clobber them (conflict)."""
        return self._rows("SELECT rev FROM versions WHERE key=? AND version>? ORDER BY version", (key, version))

    def snapshot(self, as_of_rev: int | None = None) -> dict[str, Any]:
        """All live keys and values, now or as of a global revision (for baselines and invariant checks)."""
        sql = ("SELECT max(rev) FROM versions " + ("WHERE rev<=? " if as_of_rev is not None else "") + "GROUP BY key")
        out = {}
        for v in self._rows(sql, (as_of_rev,) if as_of_rev is not None else ()):
            if not v.deleted:
                out[v.key] = v.value
        return out

    def versions_since(self, rev: int) -> list[Version]:
        """Writes after global revision `rev`, in order (the proxy's write set for one call)."""
        return self._rows("SELECT rev FROM versions WHERE rev>? ORDER BY rev", (rev,))

    def read_mark(self) -> int:
        with self._lock:
            return self._db.execute("SELECT coalesce(max(id), 0) FROM reads").fetchone()[0]

    def reads_since(self, mark: int) -> list[tuple[str, int | None]]:
        """Journaled reads after `mark`, as (key, version seen), de-duplicated in first-seen order."""
        with self._lock:
            rows = self._db.execute("SELECT key, version FROM reads WHERE id>? ORDER BY id", (mark,)).fetchall()
        return list(dict.fromkeys((k, v) for k, v in rows))

    def head_rev(self) -> int:
        with self._lock:
            return self._db.execute("SELECT coalesce(max(rev), 0) FROM versions").fetchone()[0]
