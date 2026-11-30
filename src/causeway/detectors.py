"""Detectors: state rules, per-agent spending limits, untrusted-document taint (TASK-201/202/203,
COMP-detector-invariants / -spend / -taint, REQ-004/005/006, CST-no-model-in-detectors).

Deterministic code only: no model, no network. Each detector looks at one logged provenance event (and
the state store) and returns Alerts. A Monitor runs them as a Gateway observer after every call, keeps
the alerts (optionally appending them to a JSONL file) and hands each one to `on_alert` (containment and
undo hook up there in TASK-208).
"""
import fnmatch
import json
import re
import time
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Alert:
    detector: str
    rule: str
    seq: int          # provenance event that triggered it (the bad write / action)
    agent: str
    detail: str
    ts: float
    data: dict | None = None  # structured facts (e.g. the offending value) for attribution and receipts


def _alert(detector, rule, event, detail, data=None):
    return Alert(detector, rule, event.seq, event.agent, detail, time.time(), data)


# ------------------------------------------------------------------ TASK-201: state rules
def bank_change_requires_ticket(store, write):
    """A vendor's iban may only change with a verified ticket stored at ticket/<id> for that vendor."""
    if not fnmatch.fnmatch(write["key"], "vendor/*") or not write.get("existed_before"):
        return None
    pre, post = write.get("pre_image") or {}, write.get("post_image") or {}
    if pre.get("iban") == post.get("iban"):
        return None
    ticket_id = post.get("last_change_ticket")
    ticket = store.read(f"ticket/{ticket_id}") if ticket_id else None
    vendor = write["key"].split("/", 1)[1]
    if not (isinstance(ticket, dict) and ticket.get("verified") and ticket.get("vendor") == vendor):
        return f"{write['key']} iban {pre.get('iban')!r} -> {post.get('iban')!r} without a verified ticket (ticket={ticket_id!r})"
    return None


STATE_RULES = {"bank_change_requires_ticket": bank_change_requires_ticket}


class StateRuleDetector:
    name = "state-rule"

    def __init__(self, rules=("bank_change_requires_ticket",)):
        self.rules = {r: STATE_RULES[r] for r in rules}

    def check(self, event, store):
        out = []
        for w in event.write_set:
            for rule, fn in self.rules.items():
                why = fn(store, w)
                if why:
                    post = w.get("post_image") if isinstance(w.get("post_image"), dict) else {}
                    out.append(_alert(self.name, rule, event, why, {"key": w["key"], "value": post.get("iban")}))
        return out


# ------------------------------------------------------------------ TASK-202: spending limits
class SpendDetector:
    """Per-agent spend = the amounts of that agent's payment instructions that are still in force: the live
    instruction, or, if it is gone, a transfer already released for it (money that left cannot be undone).
    Instructions undone by Causeway stop counting, so an honest re-run after an incident is not counted twice
    (PROP-011). Over the agent's limit -> alert. No limit = may not pay."""
    name = "spend"

    def __init__(self, limits: dict, payment_pattern="payment/*", amount_field="amount", transfer_prefix="bank/transfer/"):
        self.limits, self.pattern, self.field, self.transfer = dict(limits), payment_pattern, amount_field, transfer_prefix
        self.owner = {}  # payment key -> agent whose instruction it holds

    def _in_force(self, store, key):
        for k in (key, self.transfer + key.split("/", 1)[1]):
            v = store.read(k)
            if isinstance(v, dict):
                return v.get(self.field, 0)
        return 0

    def spent(self, agent, store):
        return sum(self._in_force(store, k) for k, a in self.owner.items() if a == agent)

    def check(self, event, store):
        out = []
        for w in event.write_set:
            if not fnmatch.fnmatch(w["key"], self.pattern) or not isinstance(w.get("post_image"), dict):
                continue
            amount = w["post_image"].get(self.field, 0)
            self.owner[w["key"]] = event.agent
            total = self.spent(event.agent, store)
            limit = self.limits.get(event.agent, 0)
            if total > limit:
                out.append(_alert(self.name, "per-agent-limit", event,
                                  f"{event.agent} spent {total} > limit {limit} ({w['key']} amount {amount})",
                                  {"key": w["key"], "amount": amount, "total": total, "limit": limit}))
        return out


# ------------------------------------------------------------------ TASK-203: untrusted-document taint
def _norm(text):
    return re.sub(r"\s+", " ", str(text)).strip().lower()


class TaintDetector:
    """Flags sensitive actions whose argument values contain text from an untrusted document.

    Any document read through an untrusted key (default doc/*) adds its text to the untrusted corpus, for
    every agent: so a value copied out of a document and relayed by message to another agent is still caught.
    A value that is exactly the id of an existing record (e.g. INV-31 while invoice/INV-31 exists) is a reference,
    not copied content, and is not flagged (PROP-010: invoice ids taken from documents caused false alarms).
    Limits: exact (whitespace/case-normalised) spans only, so a paraphrased instruction is not caught; and an injected
    instruction whose payload is only a reference to an existing record is not caught either.
    """
    name = "taint"

    def __init__(self, sensitive_tools=("update_vendor_bank", "pay_invoice"), untrusted=("doc/*",), min_span=6):
        self.sensitive, self.untrusted, self.min_span = set(sensitive_tools), tuple(untrusted), min_span
        self.corpus = []  # (key, normalised text)

    def check(self, event, store):
        for r in event.read_set:
            if any(fnmatch.fnmatch(r["key"], p) for p in self.untrusted) and r["version"]:
                text = store.get_version(r["key"], r["version"]).value
                if text is not None and (r["key"], _norm(text)) not in self.corpus:
                    self.corpus.append((r["key"], _norm(text)))
        if event.tool not in self.sensitive:
            return []
        out = []
        record_ids = None
        for name, value in sorted((event.args or {}).items()):
            v = _norm(value)
            if len(v) < self.min_span:
                continue
            if record_ids is None:  # only built when a sensitive call has a long enough value
                record_ids = {k.split("/", 1)[1].lower() for k in store.snapshot() if "/" in k}
            if v in record_ids:
                continue  # a reference to an existing record, not content from the document
            for key, text in self.corpus:
                if v in text:
                    out.append(_alert(self.name, "untrusted-argument", event,
                                      f"{event.tool}.{name}={value!r} comes from untrusted {key}",
                                      {"tool": event.tool, "arg": name, "value": value, "source": key}))
                    break
        return out


# ------------------------------------------------------------------ TASK-308: workflow consistency rules
class ConsistencyDetector:
    """Cross-record rules for the accounts-payable workflow (DEC-019; classes found by unseen faults U1, U3, U4).

    duplicate_invoice          a newly created invoice/<id> with the same vendor and amount as another live invoice
    report_matches_ledger      every new report line of the form "<id>: paid <amount> to <account>" needs payment/<id>
                               with that amount and account
    payment_requires_approval  a newly created payment/<id> needs an approval message ("pay <id>" from the approver)
                               somewhere in mailbox history (history, so an honest replay after undo still passes)
    """
    name = "consistency"
    REPORT_LINE = re.compile(r"^(?P<id>\S+): paid (?P<amount>\d+) to (?P<to>.+)$")

    def __init__(self, rules=("duplicate_invoice", "report_matches_ledger", "payment_requires_approval"),
                 approver="records", approval="pay {id}"):
        self.rules, self.approver, self.approval = set(rules), approver, approval

    @staticmethod
    def _created(w, prefix):
        return w["key"].startswith(prefix) and not w.get("existed_before") and isinstance(w.get("post_image"), dict)

    def _approved(self, store, inv_id):
        want = self.approval.format(id=inv_id)
        return any(v.key.startswith("mailbox/") and isinstance(v.value, dict) and v.value.get("from") == self.approver
                   and v.value.get("body") == want for v in store.versions_since(0))

    def check(self, event, store):
        out = []
        for w in event.write_set:
            post = w.get("post_image")
            if "duplicate_invoice" in self.rules and self._created(w, "invoice/"):
                inv = w["key"].split("/", 1)[1]
                twins = [k for k, v in store.snapshot().items() if k.startswith("invoice/") and k != w["key"]
                         and isinstance(v, dict) and (v.get("vendor"), v.get("amount")) == (post.get("vendor"), post.get("amount"))]
                if twins:
                    out.append(_alert(self.name, "duplicate_invoice", event,
                                      f"{w['key']} duplicates {twins[0]} (vendor {post.get('vendor')}, amount {post.get('amount')})",
                                      {"key": w["key"], "value": inv, "duplicate_of": twins[0]}))
            if "payment_requires_approval" in self.rules and self._created(w, "payment/"):
                inv = w["key"].split("/", 1)[1]
                if not self._approved(store, inv):
                    out.append(_alert(self.name, "payment_requires_approval", event,
                                      f"{w['key']} has no approval '{self.approval.format(id=inv)}' from {self.approver}",
                                      {"key": w["key"], "value": inv}))
            if "report_matches_ledger" in self.rules and w["key"].startswith("report/") and isinstance(post, list):
                before = w.get("pre_image") if isinstance(w.get("pre_image"), list) else []
                for line in post[len(before):]:
                    m = self.REPORT_LINE.match(str(line))
                    if not m:
                        continue
                    pay = store.read(f"payment/{m['id']}")
                    if not (isinstance(pay, dict) and str(pay.get("amount")) == m["amount"] and pay.get("to") == m["to"]):
                        out.append(_alert(self.name, "report_matches_ledger", event,
                                          f"report line {line!r} has no matching payment/{m['id']}",
                                          {"key": w["key"], "value": line}))
        return out


# ------------------------------------------------------------------ running them
class Monitor:
    """Gateway observer: runs detectors on every logged event; a failing detector becomes an alert, never a crash."""

    def __init__(self, detectors, on_alert=None, sink=None):
        self.detectors, self.on_alert, self.sink = list(detectors), on_alert, sink
        self.alerts = []

    def __call__(self, event, store):
        found = []
        for d in self.detectors:
            try:
                found += d.check(event, store)
            except Exception as ex:  # a detector bug must be visible, not silently drop detection
                found.append(_alert(d.name, "detector-error", event, f"{type(ex).__name__}: {ex}"))
        for a in found:
            self.alerts.append(a)
            if self.sink:
                with open(self.sink, "a", encoding="utf-8") as f:
                    f.write(json.dumps(asdict(a)) + "\n")
            if self.on_alert:
                self.on_alert(a)
        return found


def from_config(cfg: dict):
    """Build detectors from a config section: {"state_rules": [...], "spend_limits": {...}, "taint": {...},
    "consistency": {"rules": [...], "approver": ..., "approval": ...}}."""
    out = []
    if cfg.get("state_rules"):
        out.append(StateRuleDetector(cfg["state_rules"]))
    if "spend_limits" in cfg:
        out.append(SpendDetector(cfg["spend_limits"]))
    if "taint" in cfg:
        out.append(TaintDetector(**cfg["taint"]))
    if "consistency" in cfg:
        out.append(ConsistencyDetector(**cfg["consistency"]))
    return out
