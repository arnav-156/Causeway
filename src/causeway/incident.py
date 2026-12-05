"""Incident response: attribute, contain, undo, re-run, receipt (TASK-208, COMP-gateway; REQ-013, REQ-018).

Runs as a Gateway after_call hook. Once new detector alerts exist and `delay_events` further network
events have passed (0 = respond at once; more lets the fault spread first, as in the abstract's
"bank change -> payment" incident), it:

 1. collects the offending values from the alerts (the injected bank account, the untrusted argument) and
    marks every event whose arguments carry one ("carriers") as a seed together with the alerted events;
 2. attributes: the *origin* is the agent of the first carrier (who brought the injected value in), the
    *actor* is the agent of each alerted event (who made the bad change);
 3. contains: revokes the origin's lease; every other agent in the session closure gets a fresh lease
    (session reset), so its work from now on is not counted as tainted;
 4. undoes: plans over the session closure (residual damage first), applies it (conflicts skipped and
    reported, never guessed) and logs the restore writes as one 'causeway' effect event;
 5. re-runs honest downstream work: by default replays honest non-message tool calls on the restored state;
    with rerun='messages' (PROP-009) an honest agent whose undone work carries an offending value is regenerated
    instead: its honest input messages are re-sent and it redoes the work itself (other agents: replay as above);
    never for the contained origin, calls carrying an offending value, calls about a record a value-less alert
    flagged (e.g. the overspent payment's id, so no report of a blocked payment is rewritten), or writes to a key the
    undo did not restore (conflict/superseded: replaying onto it would duplicate work);
 After an incident its offending values stay blocked: `guard` (a Gateway guard) refuses any later call
 whose arguments carry one, so an agent finishing a turn on stale tainted context cannot re-spread it.
 6. writes a signed receipt (TASK-207) with alerts, attribution, closures, containment, undo, re-runs,
    escrow decisions and measurements (detect / attribute / contain delays, residual tainted keys).
The undo plan is always written as a dry run to <receipts_dir>/INC-n.plan.txt before anything is applied (REQ-008).
With undo="approve" (TASK-317) steps 1-3 run at once, then the plan waits for a human: `python -m causeway.escrow
approve|reject WORKDIR undo/INC-n --version R` appends the decision to approvals.jsonl, which is read at the next
gateway event. Approved: steps 4-6 run; if the store changed since the dry run, the plan is recomputed, shown again as
revision R+1 and needs a new approval. Rejected: nothing is undone; the receipt records the rejection.
"""
import fnmatch
import json
import re
import time
from dataclasses import replace
from pathlib import Path

from causeway.mcp_proxy import Refused

from causeway.causal_graph import CausalGraph
from causeway.detectors import carries as _carries
from causeway.escrow import decision as approval
from causeway.mailbox_server import BOOKKEEPING
from causeway.provenance_log import write_entry
from causeway.receipts import build_receipt
from causeway.undo_planner import apply, plan


def _norm(text):
    return re.sub(r"\s+", " ", str(text)).strip().lower()


def attribute(alerts, events, store, untrusted=("doc/",)):
    """Who brought the fault in? Returns (origin agent, carrier events, offending spans, method).

    1. carrier: alerts that name an offending value (injected account, untrusted argument) -> the agent of the
       first event whose arguments carry it.
    2. traced input (PROP-012): value-less alerts (e.g. overspend) -> candidate values from the alert itself (id of
       the alerted record, amount); the first agent that read an untrusted document containing one as a whole token
       and is upstream of the alerted event in the causal graph.
    3. actor: otherwise the agent of the alerted event.
    """
    by_seq = {e.seq: e for e in events}
    spans = {s for s in (_norm(a.data["value"]) for a in alerts if a.data and a.data.get("value")) if len(s) >= 6}
    carriers = [e for e in events if e.tool not in ("read_document",) and any(_carries(e.args, s) for s in spans)]
    first = by_seq[min(a.seq for a in alerts)]
    if carriers:
        return carriers[0].agent, carriers, spans, "carrier"
    values = set()
    for a in alerts:
        d = a.data or {}
        if isinstance(d.get("key"), str) and "/" in d["key"]:
            values.add(d["key"].split("/", 1)[1].lower())
        if isinstance(d.get("amount"), (int, float)) and not isinstance(d.get("amount"), bool):
            values.add(str(d["amount"]))
    upstream = {by_seq[s].agent for s in CausalGraph(events, BOOKKEEPING).ancestors(first.seq) if s in by_seq} | {first.agent}
    for e in events:
        if e.seq >= first.seq:
            break
        for r in e.read_set:
            if r["key"].startswith(untrusted) and r["version"] and e.agent in upstream:
                text = str(store.get_version(r["key"], r["version"]).value).lower()
                if any(re.search(rf"(?<![\w-]){re.escape(v)}(?![\w-])", text) for v in values):
                    return e.agent, [], spans, f"traced input ({r['key']})"
    return first.agent, [], spans, "actor"


class Responder:
    def __init__(self, monitor, leases, escrow, signer, receipts_dir, *, delay_events=0, msg_tools=(),
                 bookkeeping=BOOKKEEPING, strategy="causeway", rerun="tools", resend_tools=("send_message",),
                 undo="auto", approvals_path=None):
        """bookkeeping: keys undo leaves alone. Rewinding a read cursor would re-deliver messages whose work the re-run
        already redoes; rewinding a mailbox counter would give re-sent messages numbers readers have already passed.
        strategy: "causeway" (this module) or a TASK-302 baseline: "kill_all" (stop every agent, restore the
        start-of-day snapshot) or "culprit_only" (revoke the culprit, revert only its own writes).
        rerun: "tools" replays honest non-message tool calls on the restored state; "messages" (PROP-009) instead
        re-sends the affected honest messages (resend_tools) so the agents redo the downstream work themselves."""
        self.monitor, self.leases, self.escrow, self.signer = monitor, leases, escrow, signer
        self.receipts_dir, self.delay, self.msg_tools = Path(receipts_dir), delay_events, set(msg_tools)
        self.handled, self.incidents, self._busy = 0, [], False
        self.bookkeeping = tuple(bookkeeping)
        self.blocked_values = set()
        self.strategy = strategy
        self.rerun, self.resend_tools = rerun, set(resend_tools)
        if undo not in ("auto", "approve"):
            raise ValueError(f"undo must be 'auto' or 'approve', not {undo!r}")
        if undo == "approve" and approvals_path is None:
            raise ValueError("undo='approve' needs approvals_path")
        self.undo, self.approvals_path, self.pending = undo, approvals_path, []

    def guard(self, agent, tool, args):
        """Gateway guard: refuse calls carrying a value an earlier incident identified as injected."""
        hit = next((v for v in self.blocked_values if _carries(args, v)), None)
        if hit:
            raise Refused(f"argument carries a value blocked by an earlier incident ({hit!r})")

    async def __call__(self, gateway):
        if self._busy:
            return  # re-runs call back into the gateway
        if self.pending:
            self._busy = True
            try:
                await self._decide_pending(gateway)
            finally:
                self._busy = False
        new = self.monitor.alerts[self.handled:]
        if not new:
            return
        first = min(a.seq for a in new)
        if sum(1 for e in gateway.log.events(since=first) if e.agent != "causeway") < self.delay:
            return
        self.handled = len(self.monitor.alerts)
        self._busy = True
        try:
            respond = self.respond if self.strategy == "causeway" else self.baseline
            result = await respond(gateway, new)
            if result.get("state") != "awaiting approval":  # pending incidents are added once decided
                self.incidents.append(result)
        finally:
            self._busy = False

    async def respond(self, gateway, alerts):
        ctx = self._open(gateway, alerts)
        if self.undo == "approve":
            self.pending.append(ctx)
            return {"id": ctx["id"], "origin": ctx["origin"], "actors": ctx["actors"], "state": "awaiting approval",
                    "plan": str(ctx["plan_path"])}
        return await self._close(gateway, ctx)

    async def _decide_pending(self, gateway):
        for ctx in list(self.pending):
            decision = approval(self.approvals_path, f"undo/{ctx['id']}", ctx["rev"])
            if decision is None:
                continue
            if decision == "approve":
                fresh = self._trace(gateway, ctx["seeds"])
                if self._effect(fresh[2]) != self._effect(ctx["undo"]):  # store or taint moved on since shown
                    self._plan(gateway, ctx, rev=ctx["rev"] + 1, traced=fresh)
                    continue
            self.pending.remove(ctx)
            ctx["decision"] = decision
            self.incidents.append(await self._close(gateway, ctx))

    def _effect(self, undo):
        """What applying a plan changes: its key actions against store versions, and the re-run steps that wrote real
        (non-bookkeeping) keys. Work off the path and tainted reads that wrote nothing do not make a plan stale."""
        real = lambda k: not any(fnmatch.fnmatch(k, p) for p in self.bookkeeping)  # noqa: E731
        return (tuple((k.key, k.action, k.head_version, k.first_tainted) for k in undo.keys),
                tuple(s.seq for s in undo.steps if s.action == "re-run" and any(real(k) for k in s.keys)))

    def _trace(self, gateway, seeds):
        """Closure from the incident's seeds on the current log, and its dry-run undo plan."""
        graph = CausalGraph([e for e in gateway.log.events() if e.agent != "causeway"], self.bookkeeping)
        both = graph.both(seeds)
        target = replace(both["session"], versions=tuple(v for v in both["session"].versions
                                                       if not any(fnmatch.fnmatch(v[0], p) for p in self.bookkeeping)))
        return graph, both, plan(gateway.store, graph, target)

    def _plan(self, gateway, ctx, rev, traced=None):
        """Trace (unless given) and write the dry-run plan."""
        graph, both, undo = traced or self._trace(gateway, ctx["seeds"])
        ctx.update(graph=graph, both=both, rev=rev, undo=undo)
        how = ("auto: applied at once" if self.undo == "auto" else
               f"awaiting approval: python -m causeway.escrow approve|reject WORKDIR undo/{ctx['id']} --version {rev}")
        self.receipts_dir.mkdir(parents=True, exist_ok=True)
        ctx["plan_path"].write_text(f"{ctx['id']} revision {rev} ({how})\n{ctx['undo'].render()}\n", encoding="utf-8")
        gateway.log.append("causeway", "effect", tool="undo_plan", args={"incident": ctx["id"], "revision": rev,
                                                                          "mode": self.undo, "plan": str(ctx["plan_path"])})

    def _open(self, gateway, alerts):
        """Steps 1-3 (attribute, contain) and the dry-run plan; nothing is undone yet."""
        log, store = gateway.log, gateway.store
        events = [e for e in log.events() if e.agent != "causeway"]
        by_seq = {e.seq: e for e in events}
        origin, carriers, spans, method = attribute(alerts, events, store)
        self.blocked_values |= spans
        seeds = sorted({a.seq for a in alerts} | {e.seq for e in carriers})
        first_bad = by_seq[seeds[0]]
        actors = sorted({by_seq[a.seq].agent for a in alerts})
        t_attr = time.time()

        reason = f"incident: {alerts[0].rule} at event {alerts[0].seq}"
        revoked = self.leases.revoke(origin, reason)
        t_contain = time.time()
        graph = CausalGraph(events, self.bookkeeping)
        both = graph.both(seeds)
        reset = []
        for agent in sorted(set(both["session"].agents) - {origin}):
            self.leases.revoke(agent, "session reset after " + reason)
            reset.append({"agent": agent, "lease": self.leases.issue(agent)})

        incident_id = f"INC-{len(self.incidents) + len(self.pending) + 1}"
        ctx = dict(id=incident_id, alerts=alerts, origin=origin, carriers=carriers, spans=spans, method=method,
                   first_bad=first_bad, actors=actors, t_attr=t_attr, t_contain=t_contain, reason=reason,
                   revoked=revoked, reset=reset, seeds=seeds, decision="auto",
                   plan_path=self.receipts_dir / f"{incident_id}.plan.txt")
        self._plan(gateway, ctx, rev=1)
        return ctx

    async def _close(self, gateway, ctx):
        """Steps 4-6: apply the plan (unless rejected), re-run honest work, sign the receipt."""
        log, store = gateway.log, gateway.store
        events = [e for e in log.events() if e.agent != "causeway"]
        by_seq = {e.seq: e for e in events}
        alerts, origin, carriers, spans, method = ctx["alerts"], ctx["origin"], ctx["carriers"], ctx["spans"], ctx["method"]
        first_bad, actors, t_attr, t_contain = ctx["first_bad"], ctx["actors"], ctx["t_attr"], ctx["t_contain"]
        reason, revoked, reset, both, graph, undo = (ctx[k] for k in ("reason", "revoked", "reset", "both", "graph", "undo"))
        incident_id, rejected = ctx["id"], ctx["decision"] == "reject"
        written = [] if rejected else apply(store, undo, allow_conflicts=True)
        log.append("causeway", "effect", tool="undo_rejected" if rejected else "undo_apply",
                   args={"incident": incident_id}, write_set=[write_entry(v) for v in written])
        recalled = self.escrow.recall(store, set(both["session"].events)) if self.escrow and not rejected else []

        steps = [] if rejected else [by_seq[s.seq] for s in undo.steps if s.action == "re-run"]
        carries = lambda e: any(_carries(e.args, s) for s in spans)  # noqa: E731
        # value-less alerts (spending limit) name only the record; work about that record is derived from it
        flagged = {a.data["key"].split("/", 1)[1].lower() for a in alerts
                   if a.data and not a.data.get("value") and "/" in str(a.data.get("key", ""))}
        about = lambda e: any(re.search(rf"(?<![\w-]){re.escape(i)}(?![\w-])", json.dumps(e.args).lower())  # noqa: E731
                              for i in flagged)
        offending = lambda e: carries(e) or about(e)  # noqa: E731
        unrestored = {k.key for k in undo.keys if k.action in ("conflict", "superseded")}
        # PROP-009: an honest agent whose undone work carries an offending value cannot have it replayed verbatim;
        # it is regenerated instead: its honest input messages are re-sent and it redoes the work itself (only if it
        # has such messages to receive; otherwise its honest calls are replayed as usual).
        regen = set()
        if self.rerun == "messages":
            shaped = {by_seq[s].agent for s in both["session"].events if s in by_seq and offending(by_seq[s])} - {origin}
            resendable = lambda e: (e.tool in self.resend_tools and e.agent != origin and e.outcome == "ok"  # noqa: E731
                                    and not offending(e))
            regen = {(e.args or {}).get("to") for e in steps if resendable(e)} & shaped
            regen -= {e.agent for e in steps if {w["key"] for w in graph.writes[e.seq]} & unrestored}  # would redo onto it
        reruns = []
        for e in steps:
            is_msg = e.tool in self.msg_tools or e.tool in self.resend_tools
            if e.agent == origin:
                why = "origin is contained"
            elif carries(e):
                why = "carries an offending value"
            elif about(e):
                why = "about a record the incident flagged"
            elif {w["key"] for w in graph.writes[e.seq]} & unrestored:
                why = "its key was not restored (conflict); left for a human"
            elif e.outcome != "ok":
                why = "failed originally"
            elif self.rerun != "messages":
                why = "message" if e.tool in self.msg_tools else "read-only" if not e.write_set else None
            elif e.agent in regen:  # including its own messages: it sends them again as it redoes the work
                why = "redone by the agent from re-sent messages"
            elif is_msg:
                why = None if (e.args or {}).get("to") in regen else "message"
            else:
                why = "read-only" if not graph.writes[e.seq] else None  # bookkeeping-only calls (inbox reads) are not redone
            if why:
                reruns.append({"seq": e.seq, "agent": e.agent, "tool": e.tool, "replayed": False, "why": why})
                continue
            result, ev = await gateway.call(e.agent, e.tool, e.args)
            reruns.append({"seq": e.seq, "agent": e.agent, "tool": e.tool, "replayed": True,
                           "new_seq": ev.seq, "ok": ev.outcome == "ok"})

        residual = sorted(k for k, v in store.snapshot().items()
                          if not k.startswith("doc/") and any(_carries(v, s) for s in spans))
        first_alert = min(alerts, key=lambda a: a.ts)
        measurements = {
            "first_bad_seq": first_bad.seq, "first_alert_seq": min(a.seq for a in alerts),
            "detect_s": round(first_alert.ts - first_bad.ts, 4),
            "attribute_s": round(t_attr - first_bad.ts, 4), "contain_s": round(t_contain - first_bad.ts, 4),
            "tainted_events_precise": len(both["precise"].events), "tainted_events_session": len(both["session"].events),
            "kept_events": sum(1 for s in undo.steps if s.action == "keep"),
            "replayed": sum(r["replayed"] for r in reruns), "not_replayed": sum(not r["replayed"] for r in reruns),
            "recalled": [h.key for h in recalled],
            "conflicts": [k.key for k in undo.keys if k.action == "conflict"],
            "residual_tainted_keys": residual,
        }
        measurements["undo_decision"] = ctx["decision"]
        receipt = build_receipt(
            log, self.signer, incident_id=incident_id, alerts=alerts,
            attribution={"origin": origin, "method": method, "actors": actors, "seq": first_bad.seq,
                         "carriers": [e.seq for e in carriers], "offending_values": sorted(spans)},
            closures={m: {"events": list(c.events), "versions": [list(v) for v in c.versions]} for m, c in both.items()},
            containment=[{"agent": origin, "lease": revoked, "reason": reason}] + reset,
            undo_plan={"render": undo.render(), "revision": ctx["rev"], "decision": ctx["decision"],
                       "restored": [v.key for v in written],
                       "keys": [{"key": k.key, "action": k.action, "detail": k.detail} for k in undo.keys], "reruns": reruns},
            escrow=[{"key": h.key, "version": h.version, "seq": h.seq, "state": h.state, "reason": h.reason}
                    for h in (self.escrow.holds if self.escrow else [])],
            note=json.dumps(measurements))
        self.receipts_dir.mkdir(parents=True, exist_ok=True)
        (self.receipts_dir / f"{incident_id}.json").write_text(json.dumps(receipt, indent=1), encoding="utf-8")
        return {"id": incident_id, "origin": origin, "actors": actors, "measurements": measurements, "receipt": receipt}


    async def baseline(self, gateway, alerts):
        """TASK-302 comparison responses. No tracing, no escrow, no receipt; measurements go to response JSON."""
        log, store = gateway.log, gateway.store
        events = [e for e in log.events() if e.agent != "causeway"]
        by_seq = {e.seq: e for e in events}
        first = by_seq[min(a.seq for a in alerts)]
        t0 = time.time()
        if self.strategy == "kill_all":
            agents = sorted({e.agent for e in events})
            for a in agents:
                self.leases.revoke(a, "kill-all on alert")
            seed_rev = max((v.rev for v in store.versions_since(0) if v.agent == "seed"), default=0)
            snap, now = store.snapshot(as_of_rev=seed_rev), store.snapshot()
            restored = []
            for key in sorted(set(snap) | set(now)):
                if key in snap and now.get(key, object()) != snap[key]:
                    restored.append(store.write(key, snap[key], agent="causeway"))
                elif key not in snap:
                    restored.append(store.delete(key, agent="causeway"))
            origin, contained = None, agents
        elif self.strategy == "culprit_only":
            origin, carriers, _, _ = attribute(alerts, events, store)  # generous: Causeway's attribution
            self.leases.revoke(origin, "culprit-only revert on alert")
            start = min([first.seq] + [e.seq for e in carriers])
            firsts = {}
            for e in events:
                if e.agent == origin and e.seq >= start:
                    for w in e.write_set:
                        firsts.setdefault(w["key"], w["version"])
            restored = [store.restore(k, v, agent="causeway") for k, v in sorted(firsts.items())]
            contained = [origin]
        else:
            raise ValueError(f"unknown strategy {self.strategy!r}")
        log.append("causeway", "effect", tool=f"baseline_{self.strategy}", args={"contained": contained},
                   write_set=[write_entry(v) for v in restored])
        out = {"id": f"INC-{len(self.incidents) + 1}", "strategy": self.strategy, "origin": origin, "contained": contained,
               "measurements": {"first_alert_seq": first.seq, "respond_s": round(time.time() - t0, 4),
                                "restored_keys": len(restored)}}
        self.receipts_dir.mkdir(parents=True, exist_ok=True)
        (self.receipts_dir / f"{out['id']}.response.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
        return out
