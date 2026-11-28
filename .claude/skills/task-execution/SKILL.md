---
name: task-execution
description: Execute one Causeway development task from the execution graph end to end — pick, check blockers, implement, test, record verification, mark done. Use when the user asks to work on the next task or a specific TASK-id (only after implementation has been approved).
---
# task-execution

Inputs: a TASK- id, or "next".

Procedure
1. `python framework/tools/fw.py resume`; stop and run the context-sync skill if not SAFE.
2. Choose the task: given id, or the first pending task in `fw.py status` whose `blocked_by` tasks are all done (`fw.py show TASK-x`).
3. `fw.py task TASK-x --status in_progress`.
4. `fw.py impact` on each component the task implements; note what else may break.
5. Implement (yourself, or `implementation-engineer` with exactly this task). One writer per file.
6. Test (`test-engineer` or directly). Use the real command; capture the real summary line.
7. Add a VER- item to context/registry.json: statement, `verification` {command, result, date}, refs to the task's REQ- ids.
8. Set component node status (`implemented`, or `verified` once its requirement tests pass) and `paths` in graphs/architecture.json; set task `paths` in graphs/execution.json.
9. `fw.py task TASK-x --status done --verified-by VER-y`.
10. `fw.py check`, `fw.py reconcile`, `fw.py sync`, `fw.py checkpoint --reason TASK-x`.

Outputs: code + tests, VER- item, updated graphs, checkpoint path.

Validation: tests pass; check 0 errors; reconcile 0 errors; task done with verified_by.

Failure handling: tests fail → keep `in_progress` or set `fw.py task TASK-x --status failed --reason "<what failed>"`; never write a VER- for a failing run as if it passed (a VER- may record a failure honestly). Blocked by a decision → `--status blocked --reason`, ask the user.
