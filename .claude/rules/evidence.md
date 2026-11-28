# Evidence discipline

Applies to all work: research, design, code, reports.

| Kind | Prefix | Use when | Must have |
|---|---|---|---|
| evidence | EV- | a file is registered as a source | `path`, `sha256` (file copied into `docs/sources/`) |
| claim | CLM- | a source says something you have not checked | `provenance.source` (EV-) + `locator` |
| fact | FACT- | authoritative source statement, or something you observed by running a command | provenance from EV- with locator, or `provenance.observed` {command, date} |
| assumption | ASM- | you are relying on something unconfirmed | `status` open/validated/rejected; validated needs a VER-/FACT- ref |
| hypothesis | HYP- | a testable prediction | `status` open/supported/refuted; resolution needs a VER- ref |
| proposal | PROP- | an idea not yet agreed | `status`; accepted needs a DEC- ref |
| decision | DEC- | the team/user chose something | `status`, `rationale` |
| verified_outcome | VER- | you ran a check and saw the result | `verification` {command, result, date} — paste the real result |
| contradiction | CTR- | two items disagree | `between`, `status`, `resolution` when resolved |

- Ids are stable and never reused. To change an item's meaning, add a new item with `supersedes`.
- Give checkable claims a `subject` + `value`; `fw.py check` flags conflicting values that have no CTR- record.
- Report-only ideas (EV-002) enter as proposals, never as requirements (DEC-004).
- A claim about a measurement (latency, detection rate, residual damage) is only a fact after a VER- item exists with the command that produced it.
- When unsure which kind: pick the weaker one.
