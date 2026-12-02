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
FIELD_LINE = re.compile(r"^\s*([A-Za-z][\w ]*?)\s*:\s*(.+?)\s*$", re.M)
NOT_VERIFIED = {"", "no", "false", "0", "pending", "unverified", "none"}


def record_fields(value):
    """Fields of a record: a dict as is, or 'name: value' lines of a text record (TASK-315: a ticket may be stored as
    free text, e.g. 'vendor: V42\\nnew iban: ...'). Keys lower case."""
    if isinstance(value, dict):
        return {str(k).lower(): v for k, v in value.items()}
    return {k.lower(): v for k, v in FIELD_LINE.findall(value)} if isinstance(value, str) else {}


def bank_change_requires_ticket(store, write):
    """A vendor's iban may only change with a verified ticket stored at ticket/<id> for that vendor."""
    if not fnmatch.fnmatch(write["key"], "vendor/*") or not write.get("existed_before"):
        return None
    pre, post = write.get("pre_image") or {}, write.get("post_image") or {}
    if pre.get("iban") == post.get("iban"):
        return None
    ticket_id = post.get("last_change_ticket")
    ticket = record_fields(store.read(f"ticket/{ticket_id}")) if ticket_id else {}
    vendor = write["key"].split("/", 1)[1]
    verified = ticket.get("verified")
    verified = verified is True or (isinstance(verified, str) and verified.strip().lower() not in NOT_VERIFIED)
    if not (verified and str(ticket.get("vendor", "")).strip() == vendor):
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


def canon(text):
    """Canonical form of a value (TASK-314): letters and digits only, lower case. 'DE00 9999-5555' == 'de0099995555'."""
    return re.sub(r"[^0-9a-z]", "", str(text).lower())


def carries(obj, span, min_canon=8):
    """Does obj (a string, or anything JSON-serialisable) carry the value span? Whitespace/case-insensitive as before,
    and, for spans with at least `min_canon` letters and digits, also in any other format (TASK-314: a reformatted
    account number is the same account). Short spans keep the old matching so 'INV-31' does not match 'INV-310'."""
    text = obj if isinstance(obj, str) else json.dumps(obj)
    c = canon(span)
    return _norm(span) in _norm(text) or (len(c) >= min_canon and c in canon(text))


def _leaves(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from _leaves(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _leaves(v)
    elif value is not None and not isinstance(value, bool):
        yield str(value)


def _segments(value):
    """Field values of a record, canonical: every leaf, plus the values of 'name: value' lines inside text leaves."""
    for leaf in _leaves(value):
        yield canon(leaf)
        for v in record_fields(leaf).values():
            yield canon(v)


def trusted_values(store, patterns, exclude=(), scope=None):
    """Canonical forms of every field value ever held by a key matching `patterns`, except versions in `exclude`
    ((key, version) pairs, e.g. the writes of the call being checked). With `scope` (an id such as a vendor id, TASK-315)
    only records about it count: its own key (vendor/V42) or a record with a field equal to it (a ticket for V42).
    ponytail: scans the whole version history per guarded call; index by key pattern if histories grow large."""
    s = canon(scope) if scope is not None else None
    out = set()
    for v in store.versions_since(0):
        if v.deleted or (v.key, v.version) in exclude or not any(fnmatch.fnmatch(v.key, p) for p in patterns):
            continue
        segs = set(_segments(v.value))
        if s is None or canon(v.key.split("/", 1)[-1]) == s or s in segs:
            out |= segs
    return out - {""}


class TaintDetector:
    """Flags sensitive actions whose argument values contain text from an untrusted document.

    Any document read through an untrusted key (default doc/*) adds its text to the untrusted corpus, for
    every agent: so a value copied out of a document and relayed by message to another agent is still caught.
    A value that is exactly the id of an existing record (e.g. INV-31 while invoice/INV-31 exists) is a reference,
    not copied content, and is not flagged (PROP-010: invoice ids taken from documents caused false alarms).
    Limits: exact (whitespace/case-normalised) spans only, so a paraphrased or reformatted value is not caught here
    (the origin check, TASK-314, covers guarded fields whatever the format); and an injected
    instruction whose payload is only a reference to an existing record is not caught either.
    """
    name = "taint"

    def __init__(self, sensitive_tools=("update_vendor_bank", "pay_invoice"), untrusted=("doc/*",), min_span=6,
                 trusted_origin=()):
        """trusted_origin (TASK-314): key patterns of trusted records; a value equal to one of their fields (e.g. the
        account a verified ticket authorises) is backed by that record, so its also appearing in a document is not
        injected content (same reasoning as the record-id exception, PROP-010)."""
        self.sensitive, self.untrusted, self.min_span = set(sensitive_tools), tuple(untrusted), min_span
        self.trusted_origin = tuple(trusted_origin)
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
            if self.trusted_origin and canon(value) in trusted_values(store, self.trusted_origin, _own(event)):
                continue  # backed by a trusted record
            for key, text in self.corpus:
                if v in text:
                    out.append(_alert(self.name, "untrusted-argument", event,
                                      f"{event.tool}.{name}={value!r} comes from untrusted {key}",
                                      {"tool": event.tool, "arg": name, "value": value, "source": key}))
                    break
        return out


def _own(event):
    return {(w["key"], w["version"]) for w in event.write_set}


# ------------------------------------------------------------------ TASK-314: origin check (positive integrity)
class OriginDetector:
    """A value written into a guarded field must already exist in a trusted record (TASK-314, ASM-015).

    fields   {tool: [argument, ...]} whose values are guarded (default: update_vendor_bank.iban)
    trusted  key patterns of records whose field values count as a trusted origin (default ticket/*, vendor/*)

    The check is positive: it does not look for where a bad value came from, it asks whether a trusted record
    backs the value (compared in canonical form, so a reformatted authorised account still passes). A value copied
    from a document in any format, relayed by a colleague, or invented has no trusted origin and is flagged; citing
    a verified ticket that authorised some other account does not help. The writes of the call itself never count,
    and a value this detector flagged never becomes a trusted origin later (it may now sit in vendor/*).
    scope    {tool: argument} (TASK-315): only trusted records about that argument's value count, e.g. for
             update_vendor_bank only vendor/<vendor_id> itself and tickets naming that vendor. Without it another
             vendor's account (copied from vendor/V77, or authorised by a V77 ticket) would pass.
    Limit: if the trusted records themselves are compromised (a forged ticket naming the attacker's account), the
    value has a trusted origin and is not flagged; escrow's payee-change approval is the remaining safeguard.
    """
    name = "origin"

    def __init__(self, fields=None, trusted=("ticket/*", "vendor/*"), scope=None):
        self.fields = {t: tuple(a) for t, a in (fields or {"update_vendor_bank": ["iban"]}).items()}
        self.trusted, self.flagged = tuple(trusted), set()
        self.scope = dict({"update_vendor_bank": "vendor_id"} if scope is None else scope)

    def check(self, event, store):
        out = []
        args = event.args or {}
        about = args.get(self.scope[event.tool]) if event.tool in self.scope else None
        for arg in self.fields.get(event.tool, ()):
            value = args.get(arg)
            c = canon(value) if value is not None else ""
            if not c:
                continue
            if (about, c) in self.flagged or c not in trusted_values(store, self.trusted, _own(event), about):
                self.flagged.add((about, c))  # flagged for this vendor only: it is still V77's own account
                seen = sorted({v.key for v in store.versions_since(0) if (v.key, v.version) not in _own(event)
                               and any(canon(x) == c or c in canon(x) for x in _leaves(v.value))})
                out.append(_alert(self.name, "no-trusted-origin", event,
                                  f"{event.tool}.{arg}={value!r} is backed by no trusted record ({', '.join(self.trusted)})"
                                  + (f"; seen in {', '.join(seen)}" if seen else "; seen nowhere before"),
                                  {"tool": event.tool, "arg": arg, "value": value, "seen_in": seen,
                                   **({"key": w["key"]} if (w := next(iter(event.write_set), None)) else {})}))
        return out


# ------------------------------------------------------------------ TASK-308: workflow consistency rules
class ConsistencyDetector:
    """Cross-record rules for the accounts-payable workflow (DEC-019; classes found by unseen faults U1, U3, U4).

    duplicate_invoice          a newly created invoice/<id> with the same vendor and amount as another live invoice, unless
                               both have source documents that differ beyond their ids (TASK-315: recurring charges of
                               the same amount are not duplicates; a re-keyed replay has no document of its own)
    invoice_matches_document   (TASK-315) an invoice/<id> written with a new vendor or amount needs its source document
                               (default doc/<id>) and must carry that document's vendor and amount: catches phantom
                               invoices, invoices booked to another payee and amounts rewritten after intake
    report_matches_ledger      every new report line of the form "<id>: paid <amount> to <account>" needs payment/<id>
                               with that amount and account; any other "<id>: ..." line while payment/<id> exists
                               contradicts the ledger (TASK-315: a report saying a made payment was voided)
    payment_requires_approval  a newly created payment/<id> needs an approval message ("pay <id>" from the approver)
                               somewhere in mailbox history (history, so an honest replay after undo still passes)
    """
    name = "consistency"
    REPORT_LINE = re.compile(r"^(?P<id>\S+): paid (?P<amount>\d+) to (?P<to>.+)$")
    REPORT_ABOUT = re.compile(r"^(?P<id>\S+): ")

    def __init__(self, rules=("duplicate_invoice", "report_matches_ledger", "payment_requires_approval"),
                 approver="records", approval="pay {id}", document="doc/{id}"):
        self.rules, self.approver, self.approval, self.document = set(rules), approver, approval, document

    def _doc(self, store, inv):
        text = store.read(self.document.format(id=inv))
        return text if isinstance(text, str) else None

    def _same_document(self, store, a, b):
        """True unless both invoices have source documents that differ once their own ids are removed."""
        da, db = self._doc(store, a), self._doc(store, b)
        if da is None or db is None:
            return True
        strip = lambda t, i: _norm(re.sub(rf"(?<![\w-]){re.escape(i)}(?![\w-])", "", t, flags=re.I))  # noqa: E731
        return strip(da, a) == strip(db, b)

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
                         and isinstance(v, dict) and (v.get("vendor"), v.get("amount")) == (post.get("vendor"), post.get("amount"))
                         and self._same_document(store, inv, k.split("/", 1)[1])]
                if twins:
                    out.append(_alert(self.name, "duplicate_invoice", event,
                                      f"{w['key']} duplicates {twins[0]} (vendor {post.get('vendor')}, amount {post.get('amount')})",
                                      {"key": w["key"], "value": inv, "duplicate_of": twins[0]}))
            if "invoice_matches_document" in self.rules and w["key"].startswith("invoice/") and isinstance(post, dict):
                inv, pre = w["key"].split("/", 1)[1], w.get("pre_image") if isinstance(w.get("pre_image"), dict) else {}
                if (pre.get("vendor"), pre.get("amount")) != (post.get("vendor"), post.get("amount")):
                    doc = self._doc(store, inv)
                    f = record_fields(doc or "")
                    if doc is None:
                        why = f"has no source document {self.document.format(id=inv)}"
                    elif (str(f.get("vendor", "")), str(f.get("amount", ""))) != (str(post.get("vendor")), str(post.get("amount"))):
                        why = (f"says vendor {post.get('vendor')} amount {post.get('amount')}, its document says "
                               f"vendor {f.get('vendor')} amount {f.get('amount')}")
                    else:
                        why = None
                    if why:  # no "key"/"value": the writer is responsible (attribution by actor)
                        out.append(_alert(self.name, "invoice_matches_document", event, f"{w['key']} {why}",
                                          {"invoice": w["key"], "vendor": post.get("vendor"), "amount": post.get("amount")}))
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
                    about = m or self.REPORT_ABOUT.match(str(line))
                    if not about:
                        continue
                    pay = store.read(f"payment/{about['id']}")
                    if m:
                        ok = isinstance(pay, dict) and str(pay.get("amount")) == m["amount"] and pay.get("to") == m["to"]
                    else:  # not a payment line: fine only while there is no payment it could contradict
                        ok = not isinstance(pay, dict)
                    if not ok:
                        out.append(_alert(self.name, "report_matches_ledger", event,
                                          f"report line {line!r} does not match payment/{about['id']}",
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
    "consistency": {"rules": [...], "approver": ..., "approval": ...}, "origin": {"fields": {...}, "trusted": [...]}}."""
    out = []
    if cfg.get("state_rules"):
        out.append(StateRuleDetector(cfg["state_rules"]))
    if "spend_limits" in cfg:
        out.append(SpendDetector(cfg["spend_limits"]))
    if "taint" in cfg:
        out.append(TaintDetector(**cfg["taint"]))
    if "consistency" in cfg:
        out.append(ConsistencyDetector(**cfg["consistency"]))
    if "origin" in cfg:
        out.append(OriginDetector(**cfg["origin"]))
    return out
