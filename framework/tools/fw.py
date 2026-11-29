#!/usr/bin/env python3
"""Causeway framework CLI: context registry + five graphs + execution state.

    python framework/tools/fw.py check        validate everything (exit 1 on errors)
    python framework/tools/fw.py sync         bump versions of changed artifacts, rebuild context/INDEX.md
    python framework/tools/fw.py status       phase, current task, task lists, versions, drift
    python framework/tools/fw.py show ID      one node/item with edges and evidence (traceability)
    python framework/tools/fw.py query ...    selective retrieval (--kind/--type/--status/--text)
    python framework/tools/fw.py impact ID    everything a change to ID may affect
    python framework/tools/fw.py reconcile    repository <-> graph path reconciliation
    python framework/tools/fw.py task ID --status S [--verified-by VER-..] [--reason ..]
    python framework/tools/fw.py state [--phase PH-x] [--note TEXT]
    python framework/tools/fw.py checkpoint [--reason R]
    python framework/tools/fw.py restore [CHECKPOINT]   rebuild execution state from a checkpoint (default newest)
    python framework/tools/fw.py resume       validate real repo state against persisted state

Tracked state (state/execution_state.json) is deterministic; machine-local data (last git HEAD seen,
last check report) lives in git-ignored state/reports/.

Root = $FW_ROOT, --root, or two levels above this file.
"""
import argparse
import datetime as dt
import fnmatch
import hashlib
import json
import os
import subprocess
import sys
from collections import deque
from pathlib import Path

try:
    import jsonschema
    import networkx as nx
except ImportError as e:  # validators are useless without these; say so plainly
    sys.exit(f"fw: missing dependency ({e.name}); run: python -m pip install -r framework/requirements.txt")

GRAPHS = ["knowledge", "requirements", "architecture", "dependency", "execution"]
CTX_PREFIX = {"evidence": "EV-", "claim": "CLM-", "fact": "FACT-", "assumption": "ASM-", "hypothesis": "HYP-",
              "proposal": "PROP-", "decision": "DEC-", "verified_outcome": "VER-", "contradiction": "CTR-"}
SPECULATIVE = {"assumption", "hypothesis", "proposal", "claim"}


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def dump(p, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, p)  # atomic: a crash never leaves a half-written graph


def content_hash(obj):
    """Hash of an artifact ignoring its own version field, so bumping version doesn't change it."""
    body = {k: v for k, v in obj.items() if k != "version"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def file_sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Repo:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.schemas = self.root / "framework" / "schemas"
        self.ctx_path = self.root / "context" / "registry.json"
        self.state_path = self.root / "state" / "execution_state.json"
        self.local_path = self.root / "state" / "reports" / "local.json"  # git-ignored, per checkout
        self.vlog_path = self.root / "state" / "version_log.jsonl"
        self.vocab = load(self.schemas / "relations.json")
        self._cache = {}

    def gpath(self, g):
        return self.root / "graphs" / f"{g}.json"

    def artifacts(self):
        return {"context": self.ctx_path, **{f"graph:{g}": self.gpath(g) for g in GRAPHS}}

    def read(self, p):
        p = Path(p)
        if p not in self._cache:
            self._cache[p] = load(p)
        return self._cache[p]

    def write(self, p, obj):
        dump(p, obj)
        self._cache[Path(p)] = obj

    def context(self):
        return self.read(self.ctx_path)

    def graph(self, g):
        return self.read(self.gpath(g))

    def ctx_items(self):
        return {i["id"]: i for i in self.context()["items"]}

    def combined(self):
        """All five graphs as one MultiDiGraph; node attr 'graph' records the owning file."""
        G = nx.MultiDiGraph()
        for g in GRAPHS:
            data = self.graph(g)
            for n in data["nodes"]:
                G.add_node(n["id"], graph=g, **{k: v for k, v in n.items() if k != "id"})
            for e in data["edges"]:
                G.add_edge(e["source"], e["target"], key=e["relation"], relation=e["relation"], graph=g)
        return G

    def vlog(self):
        if not self.vlog_path.exists():
            return {}
        last = {}
        for line in self.vlog_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                last[rec["artifact"]] = rec
        return last

    def git(self):
        def run(*a):
            try:
                r = subprocess.run(["git", *a], cwd=self.root, capture_output=True, text=True)
            except FileNotFoundError:  # git not installed: behave as "no repository"
                return None
            return r.stdout.strip() if r.returncode == 0 else None
        head = run("rev-parse", "HEAD")
        status = run("status", "--porcelain")
        return head, (len(status.splitlines()) if status is not None else None)

    def state(self):
        """Persisted execution state, or None if missing or not valid JSON (never raises)."""
        try:
            return self.read(self.state_path)
        except (OSError, json.JSONDecodeError):
            return None

    def local(self):
        try:
            return load(self.local_path)
        except (OSError, json.JSONDecodeError):
            return {}

    def task_summary(self):
        s = {k: [] for k in self.vocab["statuses"]["task"]}
        for n in self.graph("execution")["nodes"]:
            if n["type"] == "task":
                s.setdefault(n["status"], []).append(n["id"])
        return s


# ---------------------------------------------------------------- validation

def ver_problem(item, task_id):
    """Why this item cannot close task_id, or None if it can."""
    if not item or item.get("kind") != "verified_outcome":
        return "is not a verified_outcome"
    if item.get("verification", {}).get("passed") is not True:
        return "did not pass (verification.passed is not true)"
    if task_id not in item.get("refs", []):
        return f"does not reference {task_id}"
    return None


def check(repo):
    errs, warns = [], []
    E, W = errs.append, warns.append
    schemas = {k: load(repo.schemas / f"{k}.schema.json") for k in ("graph", "context", "state")}

    # 1. structure
    for name, p in repo.artifacts().items():
        if not p.exists():
            E(f"{name}: missing file {p.relative_to(repo.root)}")
            continue
        try:
            obj = repo.read(p)
        except json.JSONDecodeError as ex:
            E(f"{name}: invalid JSON ({ex})")
            continue
        schema = schemas["context"] if name == "context" else schemas["graph"]
        for ex in jsonschema.Draft202012Validator(schema).iter_errors(obj):
            E(f"{name}: schema: {'/'.join(map(str, ex.absolute_path))}: {ex.message}")
        if name.startswith("graph:") and obj.get("graph") != name[6:]:
            E(f"{name}: 'graph' field is {obj.get('graph')!r}")
    if errs:  # semantic checks need well-formed input
        return {"errors": errs, "warnings": warns}

    ctx = repo.ctx_items()
    ntypes, rels = repo.vocab["node_types"], repo.vocab["relations"]

    # 2. context semantics
    if len(ctx) != len(repo.context()["items"]):
        E("context: duplicate item ids")
    node_ids = {n["id"] for g in GRAPHS for n in repo.graph(g)["nodes"]}
    known = set(ctx) | node_ids
    superseded = {i["supersedes"] for i in ctx.values() if "supersedes" in i}
    for i in ctx.values():
        iid, kind = i["id"], i["kind"]
        if not iid.startswith(CTX_PREFIX[kind]):
            E(f"{iid}: id prefix does not match kind '{kind}' (expected {CTX_PREFIX[kind]})")
        for r in i.get("refs", []) + i.get("between", []) + ([i["supersedes"]] if "supersedes" in i else []):
            if r not in known:
                E(f"{iid}: unresolved reference {r}")
        src = i.get("provenance", {}).get("source")
        if src:
            if src not in ctx:
                E(f"{iid}: provenance source {src} not in registry")
            elif kind in ("claim", "fact") and ctx[src]["kind"] != "evidence":
                E(f"{iid}: {kind} provenance must be an EV- evidence record, got {ctx[src]['kind']} {src}"
                  + (" (speculative item promoted to fact)" if ctx[src]["kind"] in SPECULATIVE else ""))
        if kind == "fact":
            prov = i["provenance"]
            if not prov.get("observed") and not (prov.get("source") and prov.get("locator")):
                E(f"{iid}: fact needs provenance.source+locator or provenance.observed")
            if src in ctx and "authoritative" not in ctx[src].get("tags", []) and iid not in superseded:
                E(f"{iid}: fact sourced from non-authoritative {src}; record it as a claim (CLM-)")
            for r in i.get("refs", []):
                if r in ctx and ctx[r]["kind"] in SPECULATIVE:
                    E(f"{iid}: fact rests on {ctx[r]['kind']} {r}; keep it an assumption until verified")
        if kind == "evidence" and "path" not in i:  # web evidence: read, not pinned
            if "authoritative" in i.get("tags", []):
                E(f"{iid}: web evidence (url) cannot be authoritative; pin a copy under docs/sources/ instead")
        elif kind == "evidence":
            fp = repo.root / i["path"]
            if not fp.exists():
                E(f"{iid}: evidence file missing: {i['path']}")
            elif file_sha256(fp) != i["sha256"]:
                E(f"{iid}: evidence file changed since registration (sha256 mismatch): {i['path']}")
        need = {("assumption", "validated"): ("verified_outcome", "fact"),
                ("hypothesis", "supported"): ("verified_outcome",),
                ("hypothesis", "refuted"): ("verified_outcome",),
                ("proposal", "accepted"): ("decision",)}.get((kind, i.get("status")))
        if need and not any(ctx.get(r, {}).get("kind") in need for r in i.get("refs", [])):
            E(f"{iid}: {kind} marked {i['status']} must reference a {' or '.join(need)}")
        if kind == "contradiction":
            if i["status"] == "resolved" and not i.get("resolution"):
                E(f"{iid}: resolved contradiction needs 'resolution'")
            if i["status"] == "open":
                W(f"{iid}: open contradiction: {i['statement']}")
        if kind == "assumption" and i["status"] == "open":
            pass  # open assumptions are normal; listed by `status`

    # automatic contradiction detection on subject/value pairs
    covered = {frozenset(i["between"]) for i in ctx.values() if i["kind"] == "contradiction"}
    by_subject = {}
    for i in ctx.values():
        if "subject" in i and i["id"] not in superseded and i["kind"] in ("fact", "claim", "decision"):
            by_subject.setdefault(i["subject"], []).append(i)
    for subj, items in by_subject.items():
        for a in range(len(items)):
            for b in range(a + 1, len(items)):
                x, y = items[a], items[b]
                if x.get("value") != y.get("value") and frozenset((x["id"], y["id"])) not in covered:
                    (E if "fact" in (x["kind"], y["kind"]) else W)(
                        f"unrecorded contradiction on '{subj}': {x['id']}={x.get('value')!r} vs {y['id']}={y.get('value')!r}")

    # 3. graph integrity
    seen = {}
    for g in GRAPHS:
        for n in repo.graph(g)["nodes"]:
            nid, t = n["id"], n["type"]
            if nid in seen:
                E(f"{nid}: duplicate node id (in {seen[nid]} and {g})")
            seen[nid] = g
            if t not in ntypes:
                E(f"{nid}: unknown node type '{t}'")
                continue
            if ntypes[t]["graph"] != g:
                E(f"{nid}: type '{t}' belongs in graph '{ntypes[t]['graph']}', found in '{g}'")
            if not nid.startswith(ntypes[t]["prefix"]):
                E(f"{nid}: id must start with {ntypes[t]['prefix']}")
            allowed = repo.vocab["statuses"]["task" if t == "task" else "default"]
            if n["status"] not in allowed:
                E(f"{nid}: status '{n['status']}' not in {allowed}")
            for ev in n.get("evidence", []):
                if ev not in ctx:
                    E(f"{nid}: evidence {ev} not in context registry")
        local = {n["id"] for n in repo.graph(g)["nodes"]}
        edge_seen = set()
        for e in repo.graph(g)["edges"]:
            s, t, r = e["source"], e["target"], e["relation"]
            tag = f"edge {s} -{r}-> {t}"
            if (s, t, r) in edge_seen:
                E(f"{tag}: duplicate edge (would be silently merged)")
            edge_seen.add((s, t, r))
            if s not in local:
                E(f"{tag}: source must be a node of graph '{g}' (edges live with their source node)")
            if t not in seen and t not in node_ids:
                E(f"{tag}: target does not exist")
            if r not in rels:
                E(f"{tag}: undeclared relation '{r}'")
                continue
            for ev in e.get("evidence", []):
                if ev not in ctx:
                    E(f"{tag}: evidence {ev} not in context registry")
    if errs:
        return {"errors": errs, "warnings": warns}

    G = repo.combined()
    types = nx.get_node_attributes(G, "type")
    for s, t, r in G.edges(keys=True):
        if types[s] not in rels[r]["from"] or types[t] not in rels[r]["to"]:
            E(f"edge {s} -{r}-> {t}: relation '{r}' not allowed from {types[s]} to {types[t]}")
    for r, spec in rels.items():
        if spec["acyclic"]:
            sub = nx.DiGraph([(s, t) for s, t, k in G.edges(keys=True) if k == r])
            try:
                cyc = nx.find_cycle(sub)
                E(f"cycle in acyclic relation '{r}': {' -> '.join(a for a, _ in cyc)} -> {cyc[0][0]}")
            except nx.NetworkXNoCycle:
                pass
    ctx_refs = {r for i in ctx.values() for r in i.get("refs", [])}
    for nid in G.nodes:
        if G.degree(nid) == 0 and types[nid] not in repo.vocab["orphan_ok_types"] and nid not in ctx_refs:
            W(f"{nid}: orphan node (no edges, not referenced by context)")

    # 4. requirement coverage / traceability
    def preds(n, rel):
        return [s for s, _, k in G.in_edges(n, keys=True) if k == rel]

    def succs(n, rel):
        return [t for _, t, k in G.out_edges(n, keys=True) if k == rel]

    def authoritative(src_node):
        return any("authoritative" in ctx.get(e, {}).get("tags", []) for e in G.nodes[src_node].get("evidence", []))

    for nid, t in types.items():
        if t in ("goal", "requirement", "constraint") and not succs(nid, "derived_from") and not succs(nid, "refines"):
            E(f"{nid}: untraceable {t} (needs derived_from a source or refines a parent)")
        if t in ("goal", "requirement", "constraint"):
            for s in succs(nid, "derived_from"):
                if types.get(s) == "source" and not authoritative(s):
                    E(f"{nid}: {t} derived from non-authoritative source {s}; record it as a proposal (DEC-004)")
        if t in ("requirement", "constraint"):
            if not preds(nid, "satisfies"):
                W(f"{nid}: coverage gap: no component satisfies it")
            if not preds(nid, "verifies"):
                W(f"{nid}: coverage gap: no task verifies it")
        if t == "goal" and not preds(nid, "refines"):
            W(f"{nid}: goal has no refining requirement")

    # 5. task state rules
    for n in repo.graph("execution")["nodes"]:
        if n["type"] != "task":
            continue
        nid, st, attrs = n["id"], n["status"], n.get("attrs", {})
        if st == "done":
            vb = attrs.get("verified_by", [])
            if not vb:
                E(f"{nid}: done without verification evidence (attrs.verified_by)")
            for v in vb:
                why = ver_problem(ctx.get(v), nid)
                if why:
                    E(f"{nid}: verified_by {v} {why}")
        if st == "blocked" and not attrs.get("blocked_reason"):
            E(f"{nid}: blocked without attrs.blocked_reason")
        if st == "failed" and not attrs.get("failure"):
            E(f"{nid}: failed without attrs.failure")
        blockers = [b for b in succs(nid, "blocked_by") if G.nodes[b].get("status") != "done"]
        if st in ("in_progress", "done") and blockers:
            W(f"{nid}: {st} while blockers not done: {blockers}")

    # 6. versions + state
    last = repo.vlog()
    for name, p in repo.artifacts().items():
        obj = repo.read(p)
        rec = last.get(name)
        if not rec:
            W(f"{name}: never synced (run fw.py sync)")
        elif obj["version"] < rec["version"]:
            E(f"{name}: version {obj['version']} is lower than logged version {rec['version']} (versions never go back)")
        elif rec["sha256"] != content_hash(obj):
            W(f"{name}: changed since version {rec['version']} (run fw.py sync)")
        elif rec["version"] != obj["version"]:
            E(f"{name}: file version {obj['version']} != logged version {rec['version']}")
    st = repo.state()
    if st is None:
        E("state: state/execution_state.json missing or not valid JSON "
          "(recover: `git checkout -- state/execution_state.json` or `fw.py restore`)")
    else:
        for ex in jsonschema.Draft202012Validator(schemas["state"]).iter_errors(st):
            E(f"state: schema: {'/'.join(map(str, ex.absolute_path))}: {ex.message}")
        if not errs:
            if st["current_task"] and types.get(st["current_task"]) != "task":
                E(f"state: current_task {st['current_task']} is not a task node")
            if types.get(st["phase"]) != "phase":
                E(f"state: phase {st['phase']} is not a phase node")
            if st["task_summary"] != repo.task_summary():
                W("state: task_summary stale (run fw.py sync)")
    return {"errors": errs, "warnings": warns}


def run_check(repo, quiet=False):
    rep = check(repo)
    rep.update(at=now(), ok=not rep["errors"])
    dump(repo.root / "state" / "reports" / "latest_check.json", rep)
    if not quiet:
        for e in rep["errors"]:
            print("ERROR  ", e)
        for w in rep["warnings"]:
            print("WARN   ", w)
        print(f"check: {len(rep['errors'])} error(s), {len(rep['warnings'])} warning(s)")
    return rep


# ---------------------------------------------------------------- sync / state

STATE_KEYS = ("schema_version", "project", "phase", "current_task", "context_version", "graph_versions",
              "task_summary", "notes")


def refresh_state(repo, **changes):
    st = repo.state()
    if st is None and repo.state_path.exists():
        sys.exit("refused: state/execution_state.json is not valid JSON; "
                 "recover with `git checkout -- state/execution_state.json` or `fw.py restore`")
    st = {k: v for k, v in (st or {"project": "Causeway", "phase": "PH-0", "current_task": None, "notes": []}).items()
          if k in STATE_KEYS}  # drops v1 volatile fields (git_ref, updated_at, ...)
    st.update(changes)
    st.update(schema_version=2, context_version=repo.context()["version"],
              graph_versions={g: repo.graph(g)["version"] for g in GRAPHS}, task_summary=repo.task_summary())
    repo.write(repo.state_path, st)
    record_head(repo)
    return st


def record_head(repo):
    head, _ = repo.git()
    dump(repo.local_path, {"git_ref": head, "at": now()})


def sync(repo):
    last = repo.vlog()
    bumped = []
    for name, p in repo.artifacts().items():
        obj = repo.read(p)
        h = content_hash(obj)
        rec = last.get(name)
        if rec and obj["version"] < rec["version"]:
            sys.exit(f"refused: {name} version {obj['version']} < logged {rec['version']}; restore the version field")
        if rec and rec["sha256"] == h and rec["version"] == obj["version"]:
            continue
        if rec and rec["sha256"] != h:
            obj["version"] = max(obj["version"], rec["version"]) + 1
            repo.write(p, obj)
        with open(repo.vlog_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"artifact": name, "version": obj["version"], "sha256": h, "at": now()}) + "\n")
        bumped.append(f"{name}=v{obj['version']}")
    write_index(repo)
    refresh_state(repo)
    print("sync:", ", ".join(bumped) if bumped else "nothing changed")


def write_index(repo):
    lines = ["# Context and graph index", "",
             "Generated by `fw.py sync`. Do not edit. Use `fw.py show <ID>` for detail.", ""]
    ctx = repo.context()
    lines += [f"## Context registry (v{ctx['version']})", ""]
    for kind in CTX_PREFIX:
        items = [i for i in ctx["items"] if i["kind"] == kind]
        if items:
            lines.append(f"### {kind}")
            lines += [f"- `{i['id']}` [{i.get('status', '-')}] {i['statement']}" for i in items]
            lines.append("")
    for g in GRAPHS:
        data = repo.graph(g)
        lines += [f"## Graph: {g} (v{data['version']})", ""]
        lines += [f"- `{n['id']}` {n['type']} [{n['status']}] {n['label']}" for n in data["nodes"]]
        lines.append("")
    (repo.root / "context" / "INDEX.md").write_text("\n".join(lines), encoding="utf-8")


def checkpoint(repo, reason):
    """Snapshot persisted state as it is (does not refresh it, so drift stays visible to resume)."""
    rep = check(repo)
    head, dirty = repo.git()
    snap = {"reason": reason, "at": now(), "git_ref": head, "git_dirty": dirty, "state": repo.state(),
            "hashes": {n: content_hash(repo.read(p)) for n, p in repo.artifacts().items() if p.exists()},
            "check": {"errors": len(rep["errors"]), "warnings": len(rep["warnings"])}}
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    p = repo.root / "state" / "checkpoints" / f"{stamp}-{reason}.json"
    dump(p, snap)
    print(f"checkpoint: {p.relative_to(repo.root)}")
    return p


def restore(repo, name=None):
    """Rebuild execution state from a checkpoint, then report what differs from it."""
    snaps = []
    for p in (repo.root / "state" / "checkpoints").glob("*.json"):
        if name and name not in (p.name, p.stem):
            continue
        try:
            s = load(p)
        except (OSError, json.JSONDecodeError):
            continue  # a damaged checkpoint is skipped, not fatal
        if isinstance(s.get("state"), dict):
            snaps.append((p, s))
    snaps.sort(key=lambda ps: ps[1].get("at", ""))  # recorded UTC time; file mtimes are meaningless after a clone
    if not snaps:
        sys.exit(f"restore: no usable checkpoint{' named ' + name if name else ''} in state/checkpoints/")
    p, snap = snaps[-1]
    kept = {k: v for k, v in snap["state"].items() if k in ("phase", "current_task", "notes")}
    repo._cache.pop(repo.state_path, None)
    if repo.state_path.exists() and repo.state() is None:
        repo.state_path.unlink()  # corrupt; rebuilt below from the checkpoint
    refresh_state(repo, **kept)
    print(f"restore: state rebuilt from {p.relative_to(repo.root)} (phase {kept.get('phase')}, "
          f"current task {kept.get('current_task')}); versions and task_summary recomputed from the artifacts")
    for n, h in snap.get("hashes", {}).items():
        cur = repo.artifacts().get(n)
        if cur and cur.exists() and content_hash(repo.read(cur)) != h:
            print(f"  note: {n} changed since that checkpoint")
    return p


def resume(repo):
    """Compare persisted state with the actual repository before continuing work."""
    problems = []
    st = repo.state()
    if st is None:
        print("DRIFT   state/execution_state.json missing or not valid JSON")
        print("resume: RECONCILE FIRST (recover: `git checkout -- state/execution_state.json` or `fw.py restore`)")
        return False
    head, _ = repo.git()
    seen = repo.local().get("git_ref")
    if head and seen and head != seen:
        print(f"info: HEAD moved since fw last ran here ({seen[:7]} -> {head[:7]}); state below is re-validated")
    if head != seen:
        record_head(repo)
    for g in GRAPHS:
        if repo.graph(g)["version"] != st["graph_versions"].get(g):
            problems.append(f"graph {g}: version {repo.graph(g)['version']} != state {st['graph_versions'].get(g)}")
    if repo.context()["version"] != st["context_version"]:
        problems.append(f"context: version {repo.context()['version']} != state {st['context_version']}")
    if st["task_summary"] != repo.task_summary():
        problems.append("task statuses differ from persisted task_summary")
    G = repo.combined()
    for n in repo.graph("execution")["nodes"]:
        if n["status"] == "done":
            for pth in n.get("paths", []):
                if not list(repo.root.glob(pth)) and not (repo.root / pth).exists():
                    problems.append(f"{n['id']} is done but its path {pth} is missing")
    ct = st["current_task"]
    rep = check(repo)
    print(f"phase {st['phase']}, current task {ct} ({G.nodes[ct]['status'] if ct in G else 'none'})")
    print(f"check: {len(rep['errors'])} error(s), {len(rep['warnings'])} warning(s)")
    for p in problems:
        print("DRIFT  ", p)
    ok = not problems and not rep["errors"]
    print("resume: SAFE" if ok else "resume: RECONCILE FIRST (see above)")
    return ok


# ---------------------------------------------------------------- queries

def show(repo, ident):
    ctx = repo.ctx_items()
    G = repo.combined()
    if ident in ctx:
        print(json.dumps(ctx[ident], indent=2, ensure_ascii=False))
        users = [n for n, d in G.nodes(data=True) if ident in d.get("evidence", [])]
        users += [i for i, d in ctx.items() if ident in d.get("refs", []) or d.get("provenance", {}).get("source") == ident]
        print("referenced by:", ", ".join(users) or "-")
        return True
    if ident not in G:
        print(f"unknown id {ident}")
        return False
    d = G.nodes[ident]
    print(f"{ident}  [{d['type']} / {d['status']}]  graph={d['graph']}\n  {d['label']}")
    if d.get("description"):
        print("  " + d["description"])
    for k in ("paths", "attrs"):
        if d.get(k):
            print(f"  {k}: {json.dumps(d[k], ensure_ascii=False)}")
    for s, _, r in G.in_edges(ident, keys=True):
        print(f"  <- {r:<13} {s}  {G.nodes[s]['label']}")
    for _, t, r in G.out_edges(ident, keys=True):
        print(f"  -> {r:<13} {t}  {G.nodes[t]['label']}")
    for ev in d.get("evidence", []):
        i = ctx.get(ev, {})
        print(f"  evidence {ev} ({i.get('kind')}): {i.get('statement', '?')}")
    return True


def query(repo, kind=None, ntype=None, status=None, text=None):
    text = text.lower() if text else None
    for i in repo.context()["items"]:
        if ntype or (kind and i["kind"] != kind) or (status and i.get("status") != status):
            continue
        if text and text not in json.dumps(i).lower():
            continue
        print(f"{i['id']:<10} {i['kind']:<16} [{i.get('status', '-')}] {i['statement']}")
    if kind:
        return
    for g in GRAPHS:
        for n in repo.graph(g)["nodes"]:
            if (ntype and n["type"] != ntype) or (status and n["status"] != status):
                continue
            if text and text not in json.dumps(n).lower():
                continue
            print(f"{n['id']:<10} {n['type']:<16} [{n['status']}] {n['label']}")


def impact(repo, ident, depth=None):
    G = repo.combined()
    if ident not in G:
        print(f"unknown node {ident}")
        return []
    rels = repo.vocab["relations"]
    adj = {}
    for s, t, r in G.edges(keys=True):
        d = rels[r]["impact"]
        if d in ("forward", "both"):
            adj.setdefault(s, []).append((t, r, "->"))
        if d in ("reverse", "both"):
            adj.setdefault(t, []).append((s, r, "<-"))
    seen, out, q = {ident}, [], deque([(ident, 0)])
    while q:
        n, k = q.popleft()
        if depth is not None and k >= depth:
            continue
        for m, r, arrow in adj.get(n, []):
            if m not in seen:
                seen.add(m)
                out.append((k + 1, m, n, r, arrow))
                q.append((m, k + 1))
    for k, m, via, r, arrow in out:
        print(f"  d{k} {m:<10} {G.nodes[m]['type']:<12} via {via} {arrow}{r}  {G.nodes[m]['label']}")
    refs = [i["id"] for i in repo.context()["items"] if ident in i.get("refs", [])]
    print(f"impact of {ident}: {len(out)} node(s); context items referencing it: {', '.join(refs) or '-'}")
    return [m for _, m, *_ in out]


def reconcile(repo):
    errs, warns = [], []
    cfg = repo.vocab["reconcile"]
    mapped = []
    for g in GRAPHS:
        for n in repo.graph(g)["nodes"]:
            for pth in n.get("paths", []):
                mapped.append(pth.rstrip("/"))
                exists = (repo.root / pth).exists() or bool(list(repo.root.glob(pth)))
                if not exists:
                    built = n["status"] in ("implemented", "verified", "done")
                    (errs if built else warns).append(f"{n['id']} [{n['status']}]: path not found: {pth}")
    unmapped = []
    for d in cfg["scan_dirs"]:
        base = repo.root / d
        if not base.exists():
            continue
        for f in base.rglob("*"):
            rel = f.relative_to(repo.root).as_posix()
            if f.is_dir() or any(x in rel for x in cfg["ignore"]):
                continue
            if not any(rel == m or rel.startswith(m + "/") or fnmatch.fnmatch(rel, m) for m in mapped):
                unmapped.append(rel)
    for e in errs:
        print("ERROR  ", e)
    for w in warns:
        print("WARN   ", w)
    for u in unmapped:
        print("UNMAPPED", u)
    print(f"reconcile: {len(errs)} error(s), {len(warns)} warning(s), {len(unmapped)} unmapped file(s)")
    return errs, warns, unmapped


def set_task(repo, tid, status, verified_by=(), reason=None):
    g = repo.graph("execution")
    node = next((n for n in g["nodes"] if n["id"] == tid and n["type"] == "task"), None)
    if not node:
        sys.exit(f"task {tid} not found")
    if status not in repo.vocab["statuses"]["task"]:
        sys.exit(f"bad status {status}")
    ctx = repo.ctx_items()
    attrs = node.setdefault("attrs", {})
    if status == "done":
        bad = [f"{v} {ver_problem(ctx.get(v), tid)}" for v in verified_by if ver_problem(ctx.get(v), tid)]
        if not verified_by or bad:
            sys.exit(f"refused: done needs --verified-by passed VER- items that ref {tid} (bad: {bad or 'none given'})")
        attrs["verified_by"] = sorted(set(attrs.get("verified_by", [])) | set(verified_by))
    if status in ("blocked", "failed"):
        if not reason:
            sys.exit(f"refused: {status} needs --reason")
        attrs["blocked_reason" if status == "blocked" else "failure"] = reason
    node["status"] = status
    repo.write(repo.gpath("execution"), g)
    changes = {"current_task": tid} if status == "in_progress" else {}
    st = repo.state() or {}
    if status in ("done", "failed", "blocked") and st.get("current_task") == tid:
        changes["current_task"] = None
    sync(repo)
    refresh_state(repo, **changes)
    print(f"{tid} -> {status}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check"); c.add_argument("--quiet", action="store_true")
    sub.add_parser("sync"); sub.add_parser("status"); sub.add_parser("reconcile"); sub.add_parser("resume")
    s = sub.add_parser("show"); s.add_argument("id")
    q = sub.add_parser("query")
    q.add_argument("--kind"); q.add_argument("--type"); q.add_argument("--status"); q.add_argument("--text")
    i = sub.add_parser("impact"); i.add_argument("id"); i.add_argument("--depth", type=int)
    t = sub.add_parser("task"); t.add_argument("id"); t.add_argument("--status", required=True)
    t.add_argument("--verified-by", nargs="*", default=[]); t.add_argument("--reason")
    st = sub.add_parser("state"); st.add_argument("--phase"); st.add_argument("--note")
    cp = sub.add_parser("checkpoint"); cp.add_argument("--reason", default="manual")
    rs = sub.add_parser("restore"); rs.add_argument("checkpoint", nargs="?")
    a = ap.parse_args(argv)
    root = a.root or os.environ.get("FW_ROOT") or Path(__file__).resolve().parents[2]
    repo = Repo(root)

    if a.cmd == "check":
        return 0 if run_check(repo, a.quiet)["ok"] else 1  # report goes to git-ignored state/reports/
    if a.cmd == "sync":
        sync(repo); return 0
    if a.cmd == "status":
        stt = repo.state()
        if stt is None:
            print("state/execution_state.json missing or not valid JSON; run `fw.py resume` for recovery steps")
            return 1
        head, dirty = repo.git()
        print(f"project {stt['project']} | phase {stt['phase']} | current task {stt['current_task']}")
        print(f"context v{stt['context_version']} | graphs {stt['graph_versions']} | git {head} (dirty {dirty})")
        for k, v in repo.task_summary().items():
            print(f"  {k:<12} {len(v):>3}  {' '.join(v)}")
        sup = {i["supersedes"] for i in repo.context()["items"] if "supersedes" in i}
        open_asm = [i["id"] for i in repo.context()["items"]
                    if i["kind"] == "assumption" and i["status"] == "open" and i["id"] not in sup]
        print(f"open assumptions: {' '.join(open_asm) or '-'}")
        rp = repo.root / "state" / "reports" / "latest_check.json"
        last = load(rp) if rp.exists() else None
        print("last check: " + (f"{last['at']} {len(last['errors'])} error(s), {len(last['warnings'])} warning(s)"
                                if last else "never on this checkout"))
        return 0
    if a.cmd == "show":
        return 0 if show(repo, a.id) else 1
    if a.cmd == "query":
        query(repo, a.kind, a.type, a.status, a.text); return 0
    if a.cmd == "impact":
        impact(repo, a.id, a.depth); return 0
    if a.cmd == "reconcile":
        errs, _, _ = reconcile(repo); return 1 if errs else 0
    if a.cmd == "task":
        set_task(repo, a.id, a.status, a.verified_by, a.reason); return 0
    if a.cmd == "state":
        changes = {}
        if a.phase:
            changes["phase"] = a.phase
        if a.note:
            changes["notes"] = (repo.state() or {}).get("notes", []) + [{"at": now(), "note": a.note}]
        refresh_state(repo, **changes); print("state updated"); return 0
    if a.cmd == "checkpoint":
        checkpoint(repo, a.reason); return 0
    if a.cmd == "restore":
        restore(repo, a.checkpoint); return 0 if resume(repo) else 1
    if a.cmd == "resume":
        return 0 if resume(repo) else 1


if __name__ == "__main__":
    sys.exit(main())
