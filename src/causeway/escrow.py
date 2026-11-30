"""Escrow of irreversible effects with automatic conditional release (TASK-206, COMP-escrow, REQ-009).

The network's payments tool only records a payment *instruction* (reversible state, payment/<id>).
Money moves only when escrow releases it: then Causeway writes bank/transfer/<id> (the irreversible
effect, the outside world). Escrow runs as a Gateway observer after the detectors:

  hold     every new or changed instruction matching `pattern` is queued with the event that made it;
  release  once `delay_events` further network (non-Causeway) events have been logged, if
             - no alert's session taint closure reaches the event that made it (inputs untainted), and
             - no alert is about that event itself (rules still pass), and
             - the instruction in the store is still exactly the held version (not undone or edited);
  block    if tainted or a rule failed; cancel if the instruction was undone/changed.
No manual release is needed for clean items (FACT-005). The delay is counted in events, not seconds, so
seeded drills are reproducible. Holds, releases, blocks and cancels are logged as 'causeway' effects.

ponytail: the queue lives in memory for one gateway run; persist it if the gateway must survive restarts.
"""
import fnmatch
from dataclasses import dataclass

from causeway.causal_graph import CausalGraph
from causeway.mailbox_server import BOOKKEEPING
from causeway.provenance_log import write_entry


@dataclass
class Hold:
    key: str
    version: int
    seq: int            # event that wrote the instruction
    agent: str
    value: object
    state: str = "held"  # held | released | blocked | cancelled
    reason: str = ""


class Escrow:
    def __init__(self, log, alerts, *, pattern="payment/*", delay_events=4, transfer_prefix="bank/transfer/",
                 unconditional=False):
        """alerts: callable returning the current list of detector Alerts (e.g. lambda: monitor.alerts).
        unconditional=True (baselines without escrow, TASK-302): release everything after the delay, no checks."""
        self.log, self.alerts, self.pattern = log, alerts, pattern
        self.delay, self.prefix = delay_events, transfer_prefix
        self.holds: list[Hold] = []
        self.unconditional = unconditional

    # Gateway observer
    def __call__(self, event, store):
        if event.agent != "causeway":
            for w in event.write_set:
                if fnmatch.fnmatch(w["key"], self.pattern) and not w.get("deleted"):
                    self.holds.append(Hold(w["key"], w["version"], event.seq, event.agent, w["post_image"]))
                    self.log.append("causeway", "effect", tool="escrow_hold", args={"key": w["key"], "version": w["version"]},
                                    parents=[event.seq])
        self.tick(store)

    def _tainted(self):
        seeds = sorted({a.seq for a in self.alerts()})
        if not seeds:
            return set(), set()
        agent_events = [e for e in self.log.events() if e.agent != "causeway"]  # Causeway's own effects never spread taint
        closure = CausalGraph(agent_events, BOOKKEEPING).closure(seeds, "session")
        return set(closure.events), set(seeds)

    def tick(self, store, *, force=False):
        """Decide every held item whose delay has passed (force=True: decide all now). Returns decided holds."""
        held = [h for h in self.holds if h.state == "held"]
        if not held:
            return []
        later = lambda h: sum(1 for e in self.log.events(since=h.seq) if e.agent != "causeway")  # noqa: E731  network events only
        due = [h for h in held if force or later(h) >= self.delay]
        if not due:
            return []
        tainted, flagged = self._tainted()
        for h in due:
            current, moved = store.history(h.key)[-1], []
            if self.unconditional:
                moved.append(store.write(self.prefix + h.key.split("/", 1)[1], h.value, agent="causeway"))
                h.state, h.reason = "released", "no escrow checks (baseline)"
            elif h.seq in flagged:
                h.state, h.reason = "blocked", "a detector alerted on the event that created it"
            elif h.seq in tainted:
                h.state, h.reason = "blocked", "its inputs are tainted (session closure from an alert reaches it)"
            elif current.version != h.version or current.deleted:
                h.state, h.reason = "cancelled", f"instruction changed since hold (now v{current.version})"
            else:
                moved.append(store.write(self.prefix + h.key.split("/", 1)[1], h.value, agent="causeway"))
                h.state, h.reason = "released", f"clean after {later(h)} network events"
            self.log.append("causeway", "effect", tool=f"escrow_{h.state}",
                            args={"key": h.key, "version": h.version, "reason": h.reason}, parents=[h.seq],
                            write_set=[write_entry(v) for v in moved])  # the transfer itself is on the record
        return due

    def tainted_released(self):
        """MET-tainted-released: released items that are tainted by the alerts known now (target 0)."""
        tainted, _ = self._tainted()
        return [h for h in self.holds if h.state == "released" and h.seq in tainted]
