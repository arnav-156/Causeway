# Causeway framework initialisation report

Date: 2026-11-27 · Task: TASK-000 · Phase: PH-0 · Claude Code 2.1.175 · Windows 11 / Python 3.13.5

## 1. Framework architecture

```
CLAUDE.md                         concise operating loop + hard rules (loaded every session)
.claude/
  settings.json                   hooks + narrow permission allow/deny
  hooks/fw_hook.py                one hook script, 6 handlers
  rules/                          evidence.md (global), context-graph-editing.md, python.md (path-scoped)
  agents/                         7 agents with handoff contracts
  skills/                         6 skills (SKILL.md each)
framework/
  schemas/                        graph / context / state JSON Schemas + relations.json (vocabulary)
  tools/fw.py                     single CLI: check, sync, status, show, query, impact, reconcile, task, state, checkpoint, resume
  requirements.txt
context/registry.json             evidence, claims, facts, assumptions, hypotheses, proposals, decisions, verified outcomes, contradictions
context/INDEX.md                  generated index (selective retrieval by grep)
graphs/{knowledge,requirements,architecture,dependency,execution}.json
state/execution_state.json        persisted execution state
state/version_log.jsonl           append-only version history (artifact, version, content sha256)
state/checkpoints/                snapshots (manual, per task, pre-compaction)
state/reports/latest_check.json   last validation report (git-ignored)
docs/sources/                     pinned copies of supplied documents
tests/test_framework.py           framework tests
```

Data flow: documents → EV- evidence → claims/facts → requirement nodes → components (satisfies) → tasks (implements/verifies) → VER- outcomes → task done. `fw.py` is the only writer of versions and state; hooks call it.

Design choices (recorded as DEC-001..004): JSON + JSON Schema + NetworkX (both already installed, diff-friendly); the execution graph *is* the task registry; sources are pinned by sha256; the abstract is authoritative for scope and report-only ideas enter as proposals.

## 2. Created and modified files

Repository was empty (FACT-007). Everything is new; nothing was overwritten. `git init` was run. (Update 2026-11-29: committed as 16e4cbb; see docs/AUDIT_2026-11-29.md.)

| Area | Files |
|---|---|
| Claude Code | `CLAUDE.md`, `.claude/settings.json`, `.claude/hooks/fw_hook.py`, `.claude/rules/{evidence,context-graph-editing,python}.md`, `.claude/agents/*.md` (7), `.claude/skills/*/SKILL.md` (6) |
| Framework | `framework/schemas/{graph,context,state}.schema.json`, `framework/schemas/relations.json`, `framework/tools/fw.py`, `framework/requirements.txt` |
| Context / graphs / state | `context/registry.json`, `context/INDEX.md` (generated), `graphs/*.json` (5), `state/execution_state.json`, `state/version_log.jsonl`, `state/checkpoints/*` |
| Evidence | `docs/sources/causeway_abstract.pdf`, `docs/sources/causeway_research_report.pdf` (copies of the two supplied PDFs) |
| Tests / docs | `tests/test_framework.py`, `docs/INIT_REPORT.md`, `.gitignore` |

Global `~/.claude` configuration was read, not modified. Project hooks run in addition to the existing global GSD hooks.

## 3. Context engineering design

- **Kinds** with distinct rules: evidence (path + sha256), claim (source says so; EV- + locator), fact (EV- + locator or an observed command), assumption, hypothesis, proposal, decision, verified_outcome (command + real result + date), contradiction.
- **Provenance**: every claim/fact points at an EV- record and a page/section locator; EV- records pin the file by sha256 and `check` fails if the file changes.
- **Stable ids**: prefix-per-kind (`EV-001`, `CLM-004`, …), never reused; meaning changes via a new item with `supersedes`.
- **No silent promotion**: errors when a fact's provenance is a claim/assumption/hypothesis/proposal, when a fact refs a speculative item, when an assumption is `validated` or a hypothesis `supported/refuted` without a VER-/FACT- reference, or a proposal `accepted` without a DEC-.
- **Contradiction detection**: explicit CTR- records (open ones surface as warnings) plus automatic detection — facts, claims and decisions sharing a `subject` with different `value` and no covering CTR- are errors (if a fact is involved) or warnings.
- **Traceability**: graph nodes carry `evidence` ids; `fw.py show <ID>` prints a node's edges and supporting items, or which nodes/items cite an evidence record.
- **Versioning / sync**: each artifact has a `version`; `fw.py sync` bumps versions of changed artifacts (content hash excludes the version field), appends to `version_log.jsonl`, regenerates `context/INDEX.md`, refreshes state.
- **Selective retrieval**: `fw.py query --kind/--type/--status/--text`, `fw.py show`, and the generated `context/INDEX.md`.

Seeded content: 2 evidence, 10 facts, 12 claims, 6 assumptions (ASM-006 validated, rest open), 3 hypotheses, 5 proposals, 4 decisions, 5 verified outcomes, 2 resolved contradictions (counts at initialisation; the 2026-11-29 audit added more, see `fw.py query`) (deadline 22 vs 13 Nov; agent naming "records" vs "CRM-Updater"). The schedule (prototype by 2 Dec, finale 9 Dec) is tracked only as claim CLM-001 because it comes from the report, not the abstract.

## 4. Graph engineering design

One schema for all five graphs (`graph.schema.json`): nodes `{id, type, label, status, description?, evidence?, paths?, attrs?}`, edges `{source, target, relation, evidence?, note?}`. Edges live in the file of their source node; cross-graph edges are normal. All five are loaded into one NetworkX `MultiDiGraph` for analysis.

`relations.json` defines 12 node types (graph, id prefix, meaning) and 20 relations, each with allowed from/to types, an `acyclic` flag, an `impact` direction and a plain-language meaning.

| Graph | Node types | Seeded |
|---|---|---|
| Knowledge | source, concept, prior_art, metric | 2 sources, 9 concepts, 8 prior art, 6 metrics |
| Requirements | goal, requirement, constraint | 5 goals, 18 requirements, 2 constraints |
| Architecture | component, interface | 16 components, 2 interfaces (all `proposed`) |
| Dependency | external_dependency | 8 (6 installed, MCP SDK + agent framework `proposed`) |
| Execution | phase, task | 4 phases, 19 tasks (TASK-000 + 18 across Phases 1–3) |

Checks in `fw.py check`: JSON Schema; unique ids across graphs; type belongs to graph; id prefix; status vocabulary; edge source in own file; dangling targets; undeclared relations; relation type-pair rules; cycles in acyclic relations (`derived_from, refines, part_of, contains, depends_on, requires, precedes, blocked_by`); orphans (warning); every goal/requirement/constraint traceable to a source (error); requirement and constraint coverage — `satisfies` + `verifies` (warning); task gating (done needs VER-, blocked/failed need reasons); version drift; state consistency.

`fw.py impact <ID>` does a BFS that follows each relation's impact direction (conservative over-approximation). `fw.py reconcile` checks node `paths` exist (error if the node is implemented/done) and lists repo files no node claims.

Dependency view = dependency.json plus `depends_on`/`uses`/`requires` edges stored with their source nodes.

## 5. Agent responsibilities

| Agent | Tools | Writes | Returns |
|---|---|---|---|
| research-analyst | Read, Grep, Glob, WebSearch, WebFetch | nothing | proposed registry items, contradictions, unverified list |
| context-engineer | Read, Grep, Glob, Edit, Bash (fw.py only) | `context/registry.json` only | ids added/updated, check result |
| graph-engineer | Read, Grep, Glob, Edit, Bash (fw.py only) | `graphs/*.json`, relations.json | node/edge changes, impact, check/reconcile |
| system-architect | Read, Grep, Glob, Bash (read-only use), Web | nothing | options, recommendation, proposed graph changes/decisions |
| implementation-engineer | Read, Grep, Glob, Edit, Write, Bash | `src/`, `tests/` for one task | files, test command + result, gaps |
| test-engineer | Read, Grep, Glob, Edit, Write, Bash | `tests/` only | command, real result, proposed VER- |
| independent-auditor | Read, Grep, Glob | nothing | verdict, findings, claims checked |

Concurrency rule (CLAUDE.md, rules, agent bodies): one writer at a time for context/, graphs/, state/ and any source file; context-engineer and graph-engineer never run in parallel; the main session integrates and is the only one that marks tasks done.

## 6. Skills

| Skill | Purpose |
|---|---|
| project-discovery | pin a new document as evidence, extract and classify findings, derive requirements |
| context-sync | resolve drift reported by `fw.py resume`, record new knowledge, sync versions/state |
| graph-validation | ordered procedure for fixing `fw.py check` errors, then reconcile, tests, sync |
| task-execution | pick → in_progress → impact → implement → test → VER- → done → checkpoint |
| impact-analysis | show + impact, grouped into re-verify / redesign / re-open actions |
| project-audit | gather machine evidence, delegate to independent-auditor, record verdict |

Each SKILL.md lists inputs, procedure, outputs, validation conditions and failure handling.

## 7. Hook configuration and safety review

| Event | Handler | Behaviour |
|---|---|---|
| SessionStart (startup/resume/clear/compact) | session-start | prints `fw.py status` + `fw.py resume` into context |
| PreToolUse Bash\|PowerShell | pre-bash | **deny**: recursive force delete, recursive delete of framework dirs, force push, `reset --hard`, `clean -f`, discard-all checkout, `branch -D`, history rewrite, DROP/TRUNCATE, `Remove-Item -Recurse`, `rmdir /s`, `del /s`, disk format, `dd`, shutdown, shell redirects over framework data, `chmod -R 777`. **ask**: `git push`, package publish, cloud deploy, kubectl/terraform apply |
| PreToolUse Write\|Edit\|MultiEdit\|NotebookEdit | pre-edit | deny edits to `docs/sources/**` and `state/version_log.jsonl` |
| PostToolUse Write\|Edit\|MultiEdit | post-edit | `fw.py check` after edits to context/graphs/state/schemas; `py_compile` for framework/hook Python; feeds errors back as a block |
| PreCompact | pre-compact | writes `state/checkpoints/<ts>-precompact.json` |
| Stop | stop | blocks once (exit 2) if check has errors or artifacts are unsynced; `stop_hook_active` prevents loops |

Safety review:
- Hook script only reads stdin, runs `fw.py` and `py_compile`; no network, no deletes, no shell interpolation of tool input (regex only).
- Any internal hook failure exits 0 with a warning so a bug cannot wedge the session (trade-off: a crashed guard fails open; the permission deny list still applies to evidence edits).
- Permissions (tightened 2026-11-29): allow only read-only `fw.py` subcommands (check, status, show, query, impact, reconcile, resume) and `python -m pytest:*`; `task`, `sync`, `state`, `checkpoint`, `restore` prompt. Deny edits to evidence, the version log and fw.py-generated files; deny reading `.env`. Accepted risk: `pytest` is allowed and agents with Write can add tests, so test code runs unprompted.
- The command guard is pattern-based. It is conservative (it also matched those strings inside a `python -c` literal during testing) and not a sandbox: obfuscated commands can evade it. Claude Code's own permission prompts remain the main control.

## 8. Validation results

All results below were observed in this session; each is also a VER- record.

| Check | Command | Result |
|---|---|---|
| Framework tests (VER-001) | `python -m pytest -q tests/test_framework.py` | 47 passed at initialisation (closing TASK-000 first exposed a test-fixture gap, 2 failures, fixed); 80 passed after the 2026-11-29 audit |
| Tests catch faults (VER-002) | 3 mutants on a scratch copy (one-off, not reproducible from repo) | each mutant failed ≥1 test |
| Hooks live in Claude Code (VER-003) | session Bash `rm -rf` + bad graph edit | denied; post-edit block with exact error |
| Config parses (VER-004) | `pytest -k claude_config` | 1 passed |
| Validation | `fw.py check` | 0 errors, 0 warnings |
| Reconciliation | `fw.py reconcile` | 0 errors, 0 warnings, 0 unmapped |
| Resume | `fw.py resume` | SAFE |
| Independent audit (VER-005) | read-only auditor over all init claims | pass_with_findings: 1 major, 8 minor, all fixed (below) |

Audit findings and fixes:

| Severity | Finding | Fix |
|---|---|---|
| major | TASK-000 mapped whole directories, so reconcile reported "0 unmapped" by construction and would hide future files | TASK-000 `paths` now list the 28 concrete init files; context/ and graphs/ removed from reconcile scan (check validates them) |
| minor | CST-prototype-window was a requirement-graph node derived only from the report (breaks DEC-004) | removed; schedule kept as claim CLM-001 |
| minor | CON-taint-closure attributed to report though the abstract states it; CON-observed-reversibility `accepted` on claim evidence and committed to COMP-escrow | re-sourced to abstract; reversibility concept set `proposed`, realises edge removed |
| minor | FACT-008 command truncated, no output; didn't cover sqlite | re-observed with full output |
| minor | VER-002 / VER-004 not reproducible | VER-004 is now a test; VER-002 marked one-off |
| minor | ASM-003 (Git Bash mechanism) validated by evidence of the consequence only | ASM-003 reopened; new ASM-006 ("$CLAUDE_PROJECT_DIR hook commands resolve") validated by VER-003 |
| minor | CST-no-model-in-detectors satisfied only by one detector, verified by none; constraints not coverage-checked | spend + taint detectors satisfy it, TASK-201..203 verify it; check now warns on constraint coverage |
| minor | fact → claim refs were not an error | now an error (test added) |
| minor | abstract outcome "rest of the network keeps working" had no requirement | REQ-018 added (from FACT-010), satisfied by lease manager + undo planner, verified by TASK-208 |

Acceptance criteria:

| Criterion | Status | Evidence |
|---|---|---|
| Claude Code configuration valid | met | VER-004, VER-003 |
| Agent definitions usable | met (2026-11-29) | definitions parse (VER-004); all 7 listed as agent types in a later session and `independent-auditor` ran the audit (VER-007) |
| Skills discoverable | met (2026-11-29) | all 6 listed in a later session; `project-audit` loaded via the Skill tool (VER-007) |
| Context structure established | met | registry + schema, `fw.py check` 0 errors |
| Graph schemas validated | met | VER-001 |
| Graph validation scripts execute | met | VER-001, check/reconcile above |
| Execution state persisted and recovered | met after fixes (2026-11-29) | at initialisation only drift *detection* existed and a fresh clone always reported drift; now tracked state is deterministic, `fw.py restore` rebuilds it from a checkpoint (VER-007) |
| Hooks reviewed and tested | met | section 7, VER-001 (all 6 handlers), VER-003 (live) |
| Existing functionality intact | met | repo was empty; global config untouched |
| Claims have evidence | met, with gap noted | VER-001..005; auditor could not check report-page locators (see limitations) |

## 9. Known limitations

- Project agents and skills created mid-session are not loaded until a new Claude Code session (confirmed loaded in a later session, 2026-11-29).
- SessionStart, PreCompact and Stop were tested by invoking the hook script directly. Later observed live: SessionStart output at session start, a real PreCompact checkpoint (20261127T234125-precompact.json).
- Bash guard is regex-based (bypassable by obfuscation; can false-positive on quoted strings). Hook failures fail open.
- Reconcile only knows files that nodes list in `paths`; it can't tell whether code really implements a requirement.
- Impact analysis is a conservative over-approximation; foundational nodes (e.g. COMP-provenance-log) reach most of the graph.
- Prior-art facts from the report (CLM-004..006) are unverified (ASM-004).
- The 18-page report is image-only; it was read by rendering pages to PNG and transcribed into claims by hand. The auditor checked every abstract-derived fact and requirement, but could not render the report, so locators for FACT-009, CLM-001..012 and PROP-001..005 are unaudited.
- The audit was run by a general-purpose agent following the auditor definition, because this session cannot load agents created after it started.

## 10. Remaining setup requirements

1. **Start a new Claude Code session** in this folder so the 7 agents and 6 skills load; confirm with `/agents`.
2. **Decide TASK-101**: implementation language (ASM-001: Python assumed) and the off-the-shelf agent framework (ASM-002). Phase 1 is blocked on it.
   When a task adds new files under src/, tests/, framework/ or .claude/, put them in a node's `paths`, or `fw.py reconcile` will report them as unmapped.
3. Install the MCP Python SDK when TASK-101 confirms Python (`DEP-mcp-sdk` is `proposed`).
4. ~~Make the first commit~~ done (16e4cbb, 53e4917).
5. Schedule: the report gives 25 Nov–2 Dec for prototyping (CLM-001); as of 27 Nov no implementation exists. Consider the report's fallback MVP (CLM-010) if time is short.
6. Teammates: the report names roles (CLM-011); each teammate needs Python + `pip install -r framework/requirements.txt`.

## 11. Operating the framework

```
python framework/tools/fw.py status          # where are we
python framework/tools/fw.py resume          # is persisted state still true?
python framework/tools/fw.py show REQ-009    # traceability for one item
python framework/tools/fw.py impact COMP-escrow
python framework/tools/fw.py query --kind assumption --status open
python framework/tools/fw.py task TASK-101 --status in_progress
python framework/tools/fw.py task TASK-101 --status done --verified-by VER-00x
python framework/tools/fw.py check && python framework/tools/fw.py sync
python framework/tools/fw.py checkpoint --reason before-demo
python -m pytest -q tests/test_framework.py
```

In Claude Code: ask for a skill by name ("run task-execution on TASK-101", "run project-audit for PH-1"), or delegate to an agent ("use the system-architect agent to compare agent frameworks for TASK-101"). The loop in CLAUDE.md applies to every task.
