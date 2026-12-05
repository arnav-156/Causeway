"""Compare a drill run's results.json with a recorded result file on outcome fields (TASK-317 regression, VER-061).

    python network/compare_results.py docs/results/<recorded>.json <run-out>/results.json

Prints every outcome difference per (fault, strategy) and the Causeway containment-time medians; exit 1 if any differ.
"""
import json
import statistics
import sys

FIELDS = ("detected", "attributed_to", "attribution_correct", "residual", "money_to_bad", "honest_lost",
          "awaiting_approval", "recalled", "fault_happened")


def key(r):
    return r["fault"], r["strategy"]


old = {key(r): r for r in json.load(open(sys.argv[1], encoding="utf-8"))}
new = {key(r): r for r in json.load(open(sys.argv[2], encoding="utf-8"))}
print(f"old {len(old)} rows, new {len(new)} rows; only old: {sorted(set(old) - set(new))}; only new: {sorted(set(new) - set(old))}")
diffs = 0
for k in sorted(set(old) & set(new)):
    for f in FIELDS:
        if f in old[k] and old[k].get(f) != new[k].get(f):
            diffs += 1
            print(f"  DIFF {k[0]} {k[1]} {f}: {old[k].get(f)} -> {new[k].get(f)}")
print(f"outcome differences: {diffs}")
cs = lambda rows: [r["contain_s"] for r in rows if r.get("contain_s") is not None and r["strategy"] == "causeway"]  # noqa: E731
for label, rows in (("old", old.values()), ("new", new.values())):
    c = cs(rows)
    if c:
        print(f"  {label} causeway contain_s: n={len(c)} median={statistics.median(c):.3f} max={max(c):.3f}")
sys.exit(1 if diffs else 0)
