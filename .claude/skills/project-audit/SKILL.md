---
name: project-audit
description: Independent audit of Causeway's state — are claimed results backed by evidence, are done tasks really verified, do graphs match the repo. Use at phase boundaries, before demos/submission, or when the user asks "is this really done?".
---
# project-audit

Inputs: scope (whole project, a phase PH-x, or specific claims).

Procedure
1. Collect machine evidence (main session):
   - `python framework/tools/fw.py check` (writes state/reports/latest_check.json)
   - `python framework/tools/fw.py reconcile`
   - `python framework/tools/fw.py status`
   - `python -m pytest -q` (whole suite)
2. Delegate to the `independent-auditor` agent with: the scope, the claims to audit, and the pasted reconcile/test output. It is read-only and did not build the work.
3. Review its findings; do not argue a finding away without new evidence.
4. Record the audit as a VER- item (command list + verdict) and each unfixed blocker/major finding as an open ASM- ("<finding> is not yet fixed") or a pending/blocked TASK- in graphs/execution.json. Use CTR- only when two recorded items genuinely disagree.
5. `fw.py sync`.

Outputs: auditor verdict, findings list, VER- id for the audit.

Validation: every blocker finding is either fixed (with new VER-) or recorded as an open item the user can see.

Failure handling: if tests or check fail, the audit verdict is `fail` — report it plainly; never edit evidence to make an audit pass.
