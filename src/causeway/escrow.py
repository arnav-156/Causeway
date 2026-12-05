"""Escrow of irreversible effects with automatic conditional release (TASK-206, COMP-escrow, REQ-009).

The network's payments tool only records a payment *instruction* (reversible state, payment/<id>).
Money moves only when escrow releases it: then Causeway writes bank/transfer/<id> (the irreversible
effect, the outside world). Escrow runs as a Gateway observer after the detectors:

  hold     every new or changed instruction matching `pattern` is queued with the event that made it;
  release  once `delay_events` further network (non-Causeway) events have been logged, if
             - no alert's session taint closure reaches the event that made it (inputs untainted), and
             - no alert is about that event itself (rules still pass), and
             - the instruction in the store is still exactly the held version (not undone or edited);
  block    if tainted or a rule failed; cancel if the instruction was undone/changed;
  approval (DEC-022) an instruction whose event read a sensitive record (`approval_reads`, e.g. vendor/* bank
             details) that differs from its trusted starting value (seeded) waits for an explicit approve/reject in
             <workdir>/approvals.jsonl, whether or not a detector fired;
  recall   (DEC-022) when an incident's taint reaches a payment already released, the transfer is recalled (mock
             bank void: marked recalled, logged); the money still left, so it is still counted as paid.
No manual release is needed for clean items (FACT-005); approval is needed only for changed payee details. The delay is counted in events, not seconds, so
seeded drills are reproducible. Holds, releases, blocks and cancels are logged as 'causeway' effects.

ponytail: the queue lives in memory for one gateway run; persist it if the gateway must survive restarts.
"""
import argparse
import fnmatch
import json
import sys
from dataclasses import dataclass
from pathlib import Path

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
    state: str = "held"  # held | released | blocked | cancelled | recalled
    reason: str = ""
    approval: str = ""   # why it needs an explicit approval ("" = none needed)
    ts: float = 0.0      # when it was held (for hold latency)


class Escrow:
    def __init__(self, log, alerts, *, pattern="payment/*", delay_events=4, transfer_prefix="bank/transfer/",
                 unconditional=False, approval_reads=(), approvals_path=None):
        """alerts: callable returning the current list of detector Alerts (e.g. lambda: monitor.alerts).
        unconditional=True (baselines without escrow, TASK-302): release everything after the delay, no checks.
        approval_reads: key patterns of sensitive records; approvals_path: JSONL of {key, decision: approve|reject}."""
        self.log, self.alerts, self.pattern = log, alerts, pattern
        self.delay, self.prefix = delay_events, transfer_prefix
        self.approval_reads, self.approvals_path = tuple(approval_reads), approvals_path
        self.holds: list[Hold] = []
        self.unconditional = unconditional

    # Gateway observer
    def __call__(self, event, store):
        if event.agent != "causeway":
            for w in event.write_set:
                if fnmatch.fnmatch(w["key"], self.pattern) and not w.get("deleted"):
                    self.holds.append(Hold(w["key"], w["version"], event.seq, event.agent, w["post_image"],
                                           approval=self._changed_inputs(event, store), ts=event.ts))
                    self.log.append("causeway", "effect", tool="escrow_hold", args={"key": w["key"], "version": w["version"]},
                                    parents=[event.seq])
        self.tick(store)

    def _changed_inputs(self, event, store):
        """Source-based check (DEC-022): sensitive records this event read whose value is not the trusted starting one."""
        changed = []
        for r in event.read_set:
            if r["version"] and any(fnmatch.fnmatch(r["key"], p) for p in self.approval_reads):
                seeded = [v for v in store.history(r["key"]) if v.agent == "seed"]
                if not seeded or store.get_version(r["key"], r["version"]).value != seeded[0].value:
                    changed.append(r["key"])
        return f"{', '.join(changed)} differs from the trusted starting record" if changed else ""

    def _decision(self, h):
        return decision(self.approvals_path, h.key, h.version)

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
            elif h.approval and self._decision(h) == "reject":
                h.state, h.reason = "blocked", f"approval rejected ({h.approval})"
            elif h.approval and self._decision(h) != "approve":
                if not h.reason:  # log the wait once; it is re-checked on every tick
                    h.reason = f"awaiting approval: {h.approval}"
                    self.log.append("causeway", "effect", tool="escrow_awaiting_approval",
                                    args={"key": h.key, "version": h.version, "reason": h.reason}, parents=[h.seq])
                continue
            else:
                moved.append(store.write(self.prefix + h.key.split("/", 1)[1], h.value, agent="causeway"))
                h.state, h.reason = "released", f"clean after {later(h)} network events"
            self.log.append("causeway", "effect", tool=f"escrow_{h.state}",
                            args={"key": h.key, "version": h.version, "reason": h.reason}, parents=[h.seq],
                            write_set=[write_entry(v) for v in moved])  # the transfer itself is on the record
        return due

    def recall(self, store, seqs):
        """Recall released transfers whose instruction event is in `seqs` (an incident's taint closure). Returns them."""
        out = []
        for h in self.holds:
            if h.state == "released" and h.seq in seqs:
                key = self.prefix + h.key.split("/", 1)[1]
                v = store.write(key, {**(store.read(key) or h.value), "recalled": True}, agent="causeway")
                h.state, h.reason = "recalled", "released before the incident reached it; transfer recalled"
                self.log.append("causeway", "effect", tool="escrow_recalled", args={"key": h.key, "version": h.version,
                                "reason": h.reason}, parents=[h.seq], write_set=[write_entry(v)])
                out.append(h)
        return out

    def tainted_released(self):
        """MET-tainted-released: released items that are tainted by the alerts known now (target 0)."""
        tainted, _ = self._tainted()
        return [h for h in self.holds if h.state == "released" and h.seq in tainted]


def decision(approvals_path, key, version):
    """Latest approve/reject for (key, version) in an approvals JSONL file, or None. An approval binds to one version
    (TASK-320): a line without a version, a malformed line or an unknown decision is ignored, never fatal."""
    path = Path(approvals_path) if approvals_path else None
    found = None
    for line in (path.read_text(encoding="utf-8", errors="replace").splitlines() if path and path.exists() else []):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        v = d.get("version") if isinstance(d, dict) else None
        if type(v) is int and v == version and d.get("key") == key and d.get("decision") in ("approve", "reject"):
            found = d["decision"]
    return found


def main(argv=None):
    """python -m causeway.escrow approve|reject WORKDIR KEY [--version N]: record a decision on an item held for approval.
    Without --version a payment key is bound to its latest version in WORKDIR/state.db at the moment the command runs
    (pass the version from the escrow_awaiting_approval event to approve exactly what was reviewed); an undo plan
    (undo/INC-n) needs the revision printed in its plan file."""
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument("decision", choices=("approve", "reject")); ap.add_argument("workdir"); ap.add_argument("key")
    ap.add_argument("--version", type=int)
    a = ap.parse_args(argv)
    if a.version is None:
        state = Path(a.workdir) / "state.db"
        if a.key.startswith("undo/") or not state.exists():
            ap.error("--version is required here (see the plan file or the escrow_awaiting_approval event)")
        from causeway.state_store import StateStore
        st = StateStore(str(state))
        try:
            history = st.history(a.key)
        finally:
            st.close()
        if not history:
            ap.error(f"no record {a.key!r} in {state}")
        a.version = history[-1].version
    d = {"key": a.key, "decision": a.decision, "version": a.version}
    with open(Path(a.workdir) / "approvals.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(d) + "\n")
    print(f"{a.decision}: {a.key} v{a.version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
