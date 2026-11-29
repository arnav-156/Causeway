"""Dry-run undo planner and applier (TASK-205, COMP-undo-planner, REQ-008, REQ-018).

plan()  turns a taint closure into a dry-run plan; nothing is changed.
  Steps (events):  seed events -> "restore"; other tainted events -> "re-run" (honest work built on
                   tainted input: its writes are undone, then it is re-run with clean inputs);
                   untainted events -> "keep" (work off the path is never touched).
  Keys:            "restore"    latest version is tainted and no honest write is interleaved:
                                restore the pre-image of the first tainted version;
                   "superseded" latest version is an honest write: already clean, leave it;
                   "conflict"   honest and tainted writes interleave: needs a human (or a re-run).
  This refines the report's rule (CLM-012, advisory) so an honest later fix is not clobbered.
apply() executes a plan through the state store's append-only restore, after checking the store has not
  changed since the dry run. Conflicts are refused unless allow_conflicts=True (then skipped, not guessed).
"""
from dataclasses import dataclass, field


class StalePlan(RuntimeError):
    """The store changed after the dry run; plan again."""


class UnresolvedConflicts(RuntimeError):
    """The plan has conflicts; resolve them or pass allow_conflicts=True to skip them."""


@dataclass(frozen=True)
class StepAction:
    seq: int
    agent: str
    action: str          # restore | re-run | keep
    keys: tuple          # keys this event wrote


@dataclass(frozen=True)
class KeyAction:
    key: str
    action: str          # restore | superseded | conflict
    head_version: int    # store version the plan was computed against
    first_tainted: int
    target: object = None        # value to restore (None + target_deleted means delete)
    target_deleted: bool = False
    detail: str = ""


@dataclass(frozen=True)
class UndoPlan:
    mode: str
    seeds: tuple
    steps: tuple
    keys: tuple
    counts: dict = field(default_factory=dict)

    def render(self) -> str:
        lines = [f"UNDO PLAN (dry run, {self.mode} closure from seed events {list(self.seeds)})"]
        for s in self.steps:
            lines.append(f"  step {s.seq:>4} {s.agent:<10} {s.action:<8} {', '.join(s.keys) or '-'}")
        for k in self.keys:
            tgt = "<delete>" if k.target_deleted else repr(k.target)
            lines.append(f"  key  {k.key:<24} {k.action:<10} "
                         + (f"-> {tgt}" if k.action == "restore" else k.detail))
        lines.append("  totals " + ", ".join(f"{a}={n}" for a, n in sorted(self.counts.items())))
        return "\n".join(lines)


def plan(store, graph, closure) -> UndoPlan:
    tainted_events, tainted_versions = set(closure.events), set(closure.versions)
    seeds = set(closure.seeds)
    steps = []
    for seq, e in graph.events.items():
        action = "keep" if seq not in tainted_events else ("restore" if seq in seeds else "re-run")
        steps.append(StepAction(seq, e.agent, action, tuple(w["key"] for w in e.write_set)))

    keys = []
    for key in sorted({k for k, _ in tainted_versions}):
        history = store.history(key)
        head = history[-1]
        tainted = sorted(v for k, v in tainted_versions if k == key)
        first = tainted[0]
        honest_after = [v.version for v in history if v.version > first and (key, v.version) not in tainted_versions]
        if (key, head.version) not in tainted_versions:
            keys.append(KeyAction(key, "superseded", head.version, first,
                                  detail=f"latest v{head.version} is honest; leave it (tainted v{tainted})"))
        elif honest_after:
            keys.append(KeyAction(key, "conflict", head.version, first,
                                  detail=f"honest v{honest_after} interleave with tainted v{tainted}"))
        else:
            v = store.get_version(key, first)
            keys.append(KeyAction(key, "restore", head.version, first, target=v.pre_image,
                                  target_deleted=not v.existed_before))
    counts = {}
    for a in [s.action for s in steps] + [f"key-{k.action}" for k in keys]:
        counts[a] = counts.get(a, 0) + 1
    return UndoPlan(closure.mode, tuple(sorted(seeds)), tuple(steps), tuple(keys), counts)


def apply(store, undo_plan: UndoPlan, *, allow_conflicts: bool = False, rerun=None, agent: str = "causeway"):
    """Apply a dry-run plan. Returns the restore Versions written. `rerun(step)` re-executes re-run steps."""
    conflicts = [k.key for k in undo_plan.keys if k.action == "conflict"]
    if conflicts and not allow_conflicts:
        raise UnresolvedConflicts(f"conflicts on {conflicts}")
    todo = [k for k in undo_plan.keys if k.action == "restore"]
    stale = [k.key for k in undo_plan.keys if store.history(k.key)[-1].version != k.head_version]
    if stale:
        raise StalePlan(f"store changed since the dry run for {stale}")  # check everything before writing anything
    written = [store.restore(k.key, k.first_tainted, agent=agent) for k in todo]
    if rerun:
        for s in undo_plan.steps:
            if s.action == "re-run":
                rerun(s)
    return written
