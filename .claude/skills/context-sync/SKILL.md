---
name: context-sync
description: Bring Causeway's context registry, graphs, versions and execution state back in line with reality after work, a session resume, a branch switch or a Stop-hook complaint. Use when fw.py reports drift, unsynced artifacts or stale state.
---
# context-sync

Inputs: none (optionally a list of things that changed this session).

Procedure
1. `python framework/tools/fw.py resume` — read every DRIFT line.
2. For each drift:
   - git HEAD moved → inspect `git log`/`git diff` since the recorded ref; record new facts/verified outcomes it implies.
   - task statuses differ → decide which is true from the repo; change via `fw.py task`, never by hand.
   - done task with missing paths → set task `failed` with reason, or fix the paths.
3. New knowledge from this session → registry items with correct kinds (no assumption-to-fact promotion).
4. `fw.py check` → fix ERRORs. Warnings about coverage gaps are allowed; note them.
5. `fw.py sync` (bumps versions, rebuilds context/INDEX.md, refreshes state).
6. `fw.py state --note "<one-line summary of what changed>"`.

Outputs: synced versions, updated state, list of fixes.

Validation: `fw.py resume` prints `resume: SAFE`; `fw.py check` 0 errors.

Failure handling: if the true state cannot be determined (e.g. task claimed done, no evidence) mark it `failed` with reason "unverified" and tell the user. Never fabricate a VER- item.
