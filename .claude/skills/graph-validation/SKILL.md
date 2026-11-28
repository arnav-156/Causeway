---
name: graph-validation
description: Validate Causeway's five graphs and context registry (schema, integrity, cycles, orphans, coverage, traceability, version drift) and fix what fails. Use after any edit to graphs/ or context/, or when fw.py check reports errors.
---
# graph-validation

Inputs: none.

Procedure
1. `python framework/tools/fw.py check` (also writes `state/reports/latest_check.json`).
2. Fix ERRORs in this order — each class can mask the next:
   1. schema / invalid JSON
   2. unknown node type, wrong prefix, wrong graph file, bad status
   3. dangling edge targets, undeclared relations, unresolved evidence/refs
   4. relation not allowed between those types (read the relation's `meaning` in relations.json; pick the right relation, do not widen the vocabulary to silence the error)
   5. cycles in acyclic relations
   6. untraceable goal/requirement/constraint
   7. task rules (done without VER-, blocked without reason)
   8. context rules (speculative item used as fact provenance, unrecorded contradictions, evidence hash mismatch)
3. Review WARNs: orphans (connect or delete), coverage gaps (expected before implementation), unsynced (run sync).
4. `python framework/tools/fw.py reconcile` for repo ↔ graph drift.
5. `python -m pytest -q tests/test_framework.py` if fw.py or schemas changed.
6. `fw.py sync`.

Outputs: check summary (errors/warnings), reconcile summary, list of fixes.

Validation: 0 errors; tests pass.

Failure handling: an evidence sha256 mismatch means a pinned source changed — do not update the hash; register the new file as new evidence and tell the user. If a fix needs a new relation type, add it to relations.json with meaning, from/to types, acyclic flag and impact direction, and record a DEC-.
