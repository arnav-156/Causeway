---
name: impact-analysis
description: Determine what a proposed change to a requirement, component, dependency, task or source document will affect across Causeway's graphs and context. Use before changing scope, swapping a library, editing a component interface, or when a source document changes.
---
# impact-analysis

Inputs: one or more node ids (or a source/evidence id), and a description of the intended change.

Procedure
1. `python framework/tools/fw.py show <ID>` for each — direct edges and evidence.
2. `python framework/tools/fw.py impact <ID>` (add `--depth 2` for a first look). Propagation follows each relation's `impact` direction in framework/schemas/relations.json; results are a conservative over-approximation.
3. For an evidence/source change: `fw.py show EV-xxx` lists items that cite it; then impact on the SRC- node.
4. Group the affected set: requirements (re-check acceptance), components (code to touch), tasks (re-open or re-verify: a done task whose verified requirement changed needs re-verification), metrics.
5. List context items that reference the affected ids (decisions and assumptions may need revisiting).

Outputs: table of affected ids by kind, with the path (via relation) and the recommended action (none / re-verify / redesign / re-open task).

Validation: every affected done task is either justified as unaffected or listed for re-verification.

Failure handling: unknown id → `fw.py query --text <keyword>` to find it. If the graph is invalid, run graph-validation first — impact on a broken graph is unreliable.
