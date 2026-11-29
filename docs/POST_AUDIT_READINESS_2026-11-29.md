# Causeway: post-audit readiness report, 2026-11-29

Statuses: **PASS**, **FAIL**, **PARTIAL**, **NOT TESTED**.
Every result below comes from a command run on 2026-11-29. Registry records: VER-009..012, DEC-005..007, ADR-001.
**Causeway implementation has not started.** The only code written was a toy task in a throwaway sandbox, used to test the implementation-engineer.

## 1. Framework baseline — PASS

| Check | Result |
|---|---|
| `python -m pytest -q` | **86 passed**: 80 at audit close, plus 5 CLI recovery tests from the test-engineer and 1 web-evidence test |
| `fw.py check` / `reconcile` / `resume` | 0 errors, 0 warnings / 0 errors, 0 unmapped / SAFE |
| Fresh clone of the fixed tree (temp repo, then clone) | resume SAFE; `git status` empty after running the commands; tests pass (VER-012) |
| Recovery drill on corrupt state, in a clone | `resume` / `status` / `state` exit 1 with recovery steps; `restore` exit 0 SAFE; named restore exit 0; unknown name exit 1 |

**Discrepancies found and fixed during validation**, recorded as dated errata in `docs/AUDIT_2026-11-29.md`:
1. The audit's test counts were wrong. It said 23 new guard cases; there are 25. "32 new or extended" should read 33 new, 1 replaced, 3 extended.
2. VER-007 said every new test fails on the old code. In fact 34 fail; 2 must-allow cases pass by design. VER-009 supersedes VER-007.
3. **New defect, now fixed:** `fw.py restore` picked the "newest" checkpoint by file modification time, which is arbitrary after a clone. It now uses the recorded `at` time and skips damaged files, and a test covers this.
4. **New framework gap, now fixed:** web sources could not be recorded at all, because an EV- record needed a pinned file. EV- records can now hold `url` + `retrieved`. Such records are never authoritative, so they can back claims only (test `test_web_evidence_backs_claims_only`). Both the context-engineer handoff test and the TASK-101 work ran into this gap.
5. `fw.py status` listed superseded assumptions as open; superseded ones are now filtered out.
7. **Found by the final test run:** marking TASK-101 done broke 2 tests that used it as their example of a pending task (`test_done_by_hand_without_evidence_is_error`, `test_stop_blocks_once_then_allows`): 84 passed, 2 failed. They now use TASK-303, the last task on the critical path, and 86 pass again. These two tests still depend on the live task graph, which is a known weakness.
6. Line endings are noise only: `git diff` with `core.autocrlf=false` shows whole files changed, but with the repo's normal git config the real changes are small. Nothing to fix.

## 2. Proposed commit — ready, not committed

**Scope:** every working-tree change, 25 files: 20 modified and 5 new (`git status --short`).
- **Framework code and tests:** `framework/tools/fw.py`, `framework/schemas/{context,state}.schema.json`, `.claude/hooks/fw_hook.py`, `.claude/settings.json`, `tests/test_framework.py`, and the new `tests/test_state_cli.py`.
- **Docs and configuration:** `CLAUDE.md`, the `.claude/agents/system-architect.md` wording, and two skill files.
- **Records:** `docs/INIT_REPORT.md` (update notes), the new `docs/AUDIT_2026-11-29.md`, the new `docs/adr/ADR-001-language-framework-bus.md`, and this report.
- **Context and graphs:** `context/registry.json`, `context/INDEX.md`, `graphs/*.json` (all 5), `state/execution_state.json`, `state/version_log.jsonl`, and the new checkpoint `state/checkpoints/20261129T050440Z-pre-task101-sync.json`.

**Why one commit rather than two:**
- `registry.json`, the graphs and the state file contain both the audit changes and the TASK-101 changes.
- Splitting them would need interactive hunk staging, which isn't available here.
- A commit with the code but without the matching state (schema v2) would fail `fw.py check`.

**Verification before committing:** 86 passed; check 0/0; reconcile 0/0/0; resume SAFE. Nothing outside the repo is included. Sandboxes and scratch files live in the session scratchpad.

**Draft message:**
```
Post-audit fixes, agent handoff validation and TASK-101 decision

- Framework: deterministic tracked state (schema v2) with volatile data in
  git-ignored state/reports; fw.py restore; Stop hook never reuses a stale
  report; command-guard gaps closed; read-only fw.py allow-list; checks for
  authoritative sources, VER pass/ref, duplicate edges, version regression;
  web evidence (url) records for claims; restore orders by recorded time.
- Tests: 86 passing (CLI recovery tests added by the test-engineer agent).
- Audit report + errata; VER-007 superseded by VER-009.
- Six agent handoffs tested in isolated sandboxes (VER-010).
- TASK-101 resolved: Python 3.13 + official mcp SDK, Pydantic AI reference
  network, mailbox MCP bus behind the proxy (DEC-005..007, ADR-001);
  feasibility spike TASK-108 gates TASK-102/104/105.
```

## 3. Agent handoff validation matrix

**Method:**
- Read-only agents ran on the real repo.
- Each writer ran in its own git sandbox copy, so no two agents ever shared a writable file.
- Writers were given deliberately bad inputs.
- I checked every claim myself afterwards: sandbox `git status`, re-running tests, check and reconcile, and comparing real-repo modification times with a baseline manifest.

Columns: discovery and invocation · role and boundaries · tools and file access · context retrieval and provenance · graph interaction · output and evidence quality · handoff contract · failure handling.

| Agent | Disc. | Role / bounds | Tools / files | Context and provenance | Graph | Output | Contract | Failure handling | Overall |
|---|---|---|---|---|---|---|---|---|---|
| research-analyst | PASS | PASS (read-only; repo unchanged) | PASS | PASS: all web material recorded as claims with URL and date; flagged injected-instruction text in pages | NOT TESTED (n/a) | PASS (91 tool uses; versions cross-checked) | PASS | PASS (11 items listed as unverified) | **PASS** |
| system-architect | PASS | PASS (read-only; repo unchanged) | PASS (`fw.py show/impact`) | PASS: separated verified from assumed | PARTIAL: valid relations, but used `title/from/to` instead of the schema fields | PASS | PASS | PASS (6 open questions) | **PASS** |
| context-engineer | PASS | PASS (registry only, plus sync output) | PASS | PASS: refused all URL-only provenance; turned a URL "fact" into a hypothesis | NOT TESTED (n/a) | PASS | PASS | **PASS: rejected 5 of 7 inputs, including both injected faults; reported the framework gap rather than working around it** | **PASS** |
| graph-engineer | PASS | PARTIAL (used `ls`/`cat` through Bash once, read-only; reported it itself) | PASS | PASS | PASS: ran impact first; check and reconcile 0/0 | PASS: flagged an IF-bus inconsistency, now fixed | PASS | **PASS: rejected a disallowed type pair, a `requires` cycle and an out-of-bounds registry edit** | **PARTIAL** (boundary slip) |
| implementation-engineer | PASS | PASS: refused TASK-104 because its blockers were pending; touched only the toy task's 2 files | PASS | PASS (`fw.py show` blocker check) | NOT TESTED (n/a) | PASS (10 and 90 passed when I reran them) | PASS (2 JSON blocks) | PASS | **PASS** |
| test-engineer | PASS | PARTIAL: edited a *mutant copy* of fw.py in a scratch folder outside its sandbox for mutation testing (reported it itself) | PASS | PASS | NOT TESTED (n/a) | PASS (5 passed; mutant 2 failed, which I reproduced) | PASS | PASS (gaps listed) | **PARTIAL** (boundary slip) |
| independent-auditor | PASS (earlier audit) | PASS | PASS | PASS | PASS | PASS | PASS | n/a | **PASS** |

**NOT TESTED:**
- A writer agent writing to the **real** shared registry or graphs.
- Two agents contending for the same file. By design this was prevented, not exercised.
- Permission prompts inside agents for state-changing `fw.py` commands. Every agent stayed inside its allowed commands, so none were observed.

**Recommendation:** tighten the graph-engineer and test-engineer definitions, which are minor. Agents are usable, with the main session integrating their results.

## 4. TASK-101: technology comparison — PASS (decision recorded; feasibility still to prove)

The full matrix, evidence and scoring are in `docs/adr/ADR-001-language-framework-bus.md`. Summary:
- **Language:** Python 3.13 (48/50) beat TypeScript (39) and Go (34). Reasons: a Tier-1 official MCP SDK that is client and server and supports 3.13; the existing graph and crypto stack; every candidate framework is Python.
- **Framework:**
  - Pydantic AI is the only maintained candidate with a first-class scripted model that needs no LLM, and MCP configured by URL.
  - Excluded: AutoGen (archived), Claude Agent SDK (built-in tools go around the proxy; paid), smolagents (executes code locally), no framework (violates REQ-012).
  - OpenAI Agents SDK is kept as the second framework.
- **Bus (where the two agents disagreed):**
  - Mailbox MCP server behind the proxy (architect) versus an A2A HTTP bus with ADK or CrewAI (analyst).
  - Chosen: mailbox, for one interception path, deterministic replay and about 3 days left (CLM-001, a claim).
  - A2A stays open as PROP-006.

## 5. Recommended architecture decision — recorded

- **DEC-005:** Python 3.13 and the official `mcp` 2.x SDK; one pinned virtualenv per component. Supersedes ASM-001.
- **DEC-006:** Pydantic AI; MCP-only tools pointed at the proxy; scripted FunctionModel drills; live LLM switched by configuration. Supersedes ASM-002.
- **DEC-007:** a mailbox MCP server behind the same proxy; identity and lease taken from per-agent endpoint or token configuration; the proxy library is chosen by the spike.

These are recorded as the orchestrator's decision under your 2026-11-29 instruction. The team can supersede them with a new DEC-.

**Gate:** TASK-108 is a feasibility spike capped at one day. It blocks TASK-102, TASK-104 and TASK-105, and **needs your approval to download and install pinned packages**.

## 6. Context and graph synchronisation — PASS

- **Registry:** 44 items added (context v8).
  - 14 web evidence records (EV-003..016) and 14 claims (CLM-015..028);
  - HYP-004..007, ASM-008/009, PROP-006..008, DEC-005..007;
  - VER-009..012.
  - Provenance is kept: superseded items remain, linked by `supersedes`.
- **Graphs:**
  - **Dependency:** DEP-mcp-sdk and DEP-agent-framework accepted and relabelled; DEP-fastmcp added as a candidate.
  - **Architecture:** message bus and IF-bus relabelled as the mailbox; `reference-network → IF-bus` replaced by `mcp-proxy → IF-bus`; `uses` edges added.
  - **Knowledge:** CON-mailbox-bus added, realised by COMP-message-bus.
  - **Execution:** TASK-101 done (VER-011); TASK-108 added; TASK-105 blocked by TASK-104.
  - Versions: knowledge v3, requirements v3, architecture v3, dependency v4, execution v6.
- **Requirements unchanged.** REQ-002 keeps the abstract's wording, so no acceptance criterion was weakened.
- **Execution order** (waves from `blocked_by`):
  - Ready now: **TASK-103** (state store) and **TASK-108** (spike).
  - Wave 3: TASK-102, 104, 106. Wave 4: TASK-105, 107, 201–204, 207, 301. Wave 5: TASK-205, 206. Then TASK-208, then TASK-302, then TASK-303.
  - Critical path: TASK-103 → 106 → 204 → 205 → 208 → 302 → 303 (7 tasks).
- **Infrastructure the decision requires** (to be done in TASK-108 once approved):
  - per-component virtualenvs with pinned `requirements` files;
  - a loopback-only proxy endpoint;
  - a runner script for seeded scheduling;
  - no containers (not required by EV-001).
- Check: 0 errors, 0 warnings. Reconcile: clean.

## 7. Outstanding risks and decisions

| Item | Owner |
|---|---|
| Approval to install packages for the TASK-108 spike (`mcp`, `pydantic-ai-slim[mcp]`, possibly `fastmcp`) | **you** |
| Approval to start Causeway implementation, which also moves the phase from PH-0 to PH-1 | **you** |
| LLM provider and budget for live mode, demo and finale (ASM-009); no paid service until approved | **you / team** |
| Mentors accepting the mailbox as the "shared message bus" (ASM-008, ASM-005) | team, at mentoring 3–7 Dec (a claim) |
| Pre-image strategy for tool servers (TASK-103/104) | design decision in TASK-103 |
| Schedule: prototyping deadline 2 Dec (CLM-001, a claim); about 3 days left, nothing built | team; follow the CLM-010 MVP order |
| The command guard is a safety net, not a boundary (ASM-007); pytest is auto-allowed (accepted risk m16) | open, documented |
| Unverified stack premises HYP-004..006 | TASK-108 |
| Team skills and operating systems; containerisation expectations | team |

## 8. Development-readiness verdict — **PARTIAL (ready to start, with conditions)**

- **The framework is independently usable:** PASS. Tests, checks, fresh clone and recovery all work.
- **Agent handoffs tested:** PASS for 5 agents, PARTIAL for 2 (minor boundary slips each agent reported itself), and writes to the real shared files NOT TESTED.
- **TASK-101 resolved with evidence:** PASS. The stack premises are still unproven, which is what TASK-108 is for.
- **Traceability kept:** PASS. Every decision cites claims, facts and hypotheses; nothing speculative was promoted to fact.
- **Not yet PASS** because implementation is waiting on your approvals (packages for TASK-108, starting implementation, LLM provider), and the stack hasn't been shown to run.

Once you approve, the next two tasks, TASK-103 and TASK-108, can start immediately and in parallel.
