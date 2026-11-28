---
paths:
  - "context/**"
  - "graphs/**"
  - "state/**"
  - "framework/schemas/**"
---
# Editing context, graphs and state

- Only the main session edits these files. Subagents propose changes in their report.
- Edges live in the graph file of their source node. Every relation must exist in `framework/schemas/relations.json`; read its `meaning` before using it. New relation or node type = edit relations.json first, with a meaning and impact direction.
- Each requirement needs `derived_from` a source (or `refines` a parent). Each requirement should end up with a component that `satisfies` it and a task that `verifies` it.
- Do not edit `version` fields, `state/version_log.jsonl`, `context/INDEX.md` or `state/execution_state.json` by hand. Use `fw.py sync`, `fw.py task`, `fw.py state`.
- Task status changes go through `fw.py task` (it refuses `done` without VER- evidence and `blocked`/`failed` without a reason).
- After editing: the PostToolUse hook runs `fw.py check`; fix any ERROR before continuing. Finish with `fw.py sync`.
- Node `paths` must point at real repo files once the node is implemented/done; `fw.py reconcile` reports drift and unmapped files.
