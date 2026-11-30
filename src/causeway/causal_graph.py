"""Causal graph and taint closure over provenance events (TASK-204, COMP-causal-graph, REQ-007).

Edges: writer -> reader whenever an event read the exact (key, version) another event wrote, plus
explicit parent links. The closure walks forward from the seed (first bad write) through everything
that read what it wrote, transitively (REQ-007).

Two modes, both reported (CLM-012, advisory):
- "precise": pure data flow. Misses taint an agent carries in its own context between calls.
- "session": over-approximation. Once an agent session (lease, else agent) touched tainted data, all
  its later events count as tainted. Trades more collateral loss for less residual damage.

Input events are provenance_log.Event objects (duck-typed: seq, agent, lease, read_set, write_set, parents).
"""
import fnmatch
from dataclasses import dataclass

import networkx as nx

MODES = ("precise", "session")


@dataclass(frozen=True)
class Closure:
    mode: str
    seeds: tuple
    events: tuple          # tainted event seqs, ascending (seeds included)
    versions: tuple        # tainted (key, version) pairs, sorted
    agents: tuple          # agents with at least one tainted event, sorted


def _session(e):
    return e.lease or e.agent


class CausalGraph:
    def __init__(self, events, bookkeeping=()):
        """bookkeeping: key patterns (e.g. message counters) that carry no data, so no taint flows through them."""
        self.events = {e.seq: e for e in sorted(events, key=lambda e: e.seq)}
        keep = lambda entries: [x for x in entries if not any(fnmatch.fnmatch(x["key"], p) for p in bookkeeping)]  # noqa: E731
        self.reads = {s: keep(e.read_set) for s, e in self.events.items()}
        self.writes = {s: keep(e.write_set) for s, e in self.events.items()}
        self.g = nx.DiGraph()
        writer = {}  # (key, version) -> seq that wrote it
        for s, e in self.events.items():
            self.g.add_node(s, agent=e.agent)
            for p in e.parents:
                if p in self.events:
                    self.g.add_edge(p, s, via="parent")
            for r in self.reads[s]:
                w = writer.get((r["key"], r["version"]))
                if w is not None and w != s:
                    self.g.add_edge(w, s, via=f"{r['key']}@{r['version']}")
            for w in self.writes[s]:
                writer[(w["key"], w["version"])] = s

    def ancestors(self, seq: int) -> set:
        """Events that `seq` causally depends on (for attribution: who fed this event)."""
        return nx.ancestors(self.g, seq)

    def closure(self, seeds, mode: str = "precise") -> Closure:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        seeds = tuple(sorted(set(seeds)))
        if not seeds:
            raise ValueError("at least one seed event is needed")
        missing = [s for s in seeds if s not in self.events]
        if missing:
            raise KeyError(f"unknown seed events {missing}")
        tainted, versions = set(seeds), set()
        tainted_since = {}  # session -> first tainted seq (session mode)
        for seq, e in self.events.items():  # ascending seq = causal order
            if seq < seeds[0]:
                continue
            hit = seq in tainted
            hit = hit or any((r["key"], r["version"]) in versions for r in self.reads[seq])
            hit = hit or any(p in tainted for p in e.parents)
            if mode == "session":
                s = _session(e)
                hit = hit or (s in tainted_since and seq > tainted_since[s])
            if hit:
                tainted.add(seq)
                versions.update((w["key"], w["version"]) for w in self.writes[seq])
                tainted_since.setdefault(_session(e), seq)
        return Closure(mode, seeds, tuple(sorted(tainted)), tuple(sorted(versions)),
                       tuple(sorted({self.events[s].agent for s in tainted})))

    def both(self, seeds) -> dict:
        """Precise and session closures side by side (report both numbers, CLM-012)."""
        return {m: self.closure(seeds, m) for m in MODES}
