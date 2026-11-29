# ADR-001: Implementation language, agent framework and message-bus design (TASK-101)

- **Status:** accepted on 2026-11-29. The orchestrating session made this decision because the user's 2026-11-29 instruction was to "Resolve TASK-101". The team can replace it with a new DEC- item that supersedes these.
- **Registry:** DEC-005 (language), DEC-006 (framework), DEC-007 (bus and identity). Evaluation: VER-011. Feasibility gate: TASK-108 (spike).
- **Evidence kinds:** **[REQ]** a verified project requirement (EV-001, the authoritative abstract). **[CLM]** a claim from a source we have not checked ourselves (web pages, EV-003..016, and the advisory report EV-002). **[ASM]/[HYP]** an assumption or a testable prediction. **[REC]** our recommendation.

## 1. What the decision must satisfy (verified requirements)

| Ref | Requirement (EV-001) |
|---|---|
| REQ-012 / FACT-003 | Four-agent reference network (intake, records, payments, reporting) "on an existing framework, with no Causeway-specific code inside it". **[REQ]** |
| REQ-001/002 / FACT-012 | "Every tool call and every message between agents passes through Causeway, over MCP and a shared message bus"; every event records agent, read set, write set and pre-image in a hash-chained log; "the agents themselves are not modified". **[REQ]** |
| CST-no-model-in-detectors / FACT-004 | Detectors never call a model. **[REQ]** |
| REQ-007/008 / FACT-013 | Forward taint closure from the first bad write; dry-run restore / re-run / keep. **[REQ]** |
| REQ-010/011 / FACT-014 | Revoke the faulty agent's access; signed receipts that anyone can check offline. **[REQ]** |
| REQ-014..017 / FACT-006, FACT-015 | Fault drills, comparison against 3 baselines, measured times and losses, misses reported. **[REQ]** Seeded, repeatable runs are **our methodological requirement**, inferred from "measured" and "compare". It is not a quoted requirement. |

**Not established by any source**, so it stays an open question rather than an invented requirement:
- the LLM provider and budget;
- the team's language skills and operating systems;
- whether containerisation is expected;
- whether judges accept a particular bus transport (ASM-005, ASM-008).

## 2. Evidence gathered

- **Two independent agent runs on 2026-11-29**, recorded in VER-010:
  - `research-analyst`: 91 tool uses, all web content recorded as claims;
  - `system-architect`: read-only `fw.py show/impact`, plus its own web checks.
- **Version figures both runs found separately:**
  - `mcp` 2.3.0 [CLM-015, EV-003];
  - `pydantic-ai` 2.77.0, released 2026-11-28 [CLM-017, EV-005].
- **Environment** (FACT-011, observed): Python 3.13.5, networkx, cryptography, pytest and sqlite are installed. The MCP SDK and agent frameworks are **not installed**.
- **Advisory report (EV-002):**
  - It never names a language or framework; it only says the MCP Python SDK "can act as client and server" (CLM-013, p15).
  - It asks for "a message bus all inter-agent messages must cross" (p15) and a swapped-in second framework (p15, PROP-004).
  - Its schedule puts the network and proxy on D1 = 25 Nov (CLM-009). Prototyping ends 2 Dec (CLM-001, a claim). About 3 days remain, and no Causeway code exists.

## 3. Alternatives

### 3a. Language
Scores are 1 to 5 (higher is better). C1 functional · C2 method/algorithms · C3 ecosystem maturity · C4 performance · C5 dev/test complexity · C6 integration · C7 maintainability · C8 architecture fit · C9 reproducibility · C10 risk/migration.

| Option | C1 | C2 | C3 | C4 | C5 | C6 | C7 | C8 | C9 | C10 | Key evidence |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **Python 3.13** | 5 | 5 | 5 | 4 | 5 | 5 | 4 | 5 | 5 | 5 | Tier-1 official SDK that is client and server, supports 3.13 [CLM-015, CLM-016]; graph and crypto stack already installed and the framework tooling is Python [FACT-011]; every candidate framework is Python [CLM-017, CLM-021..023] |
| TypeScript | 5 | 3 | 5 | 4 | 3 | 4 | 4 | 5 | 4 | 2 | Tier-1 SDK v2 [CLM-016]; would add a second toolchain next to the Python framework; nothing installed |
| Go | 4 | 3 | 3 | 5 | 2 | 4 | 4 | 4 | 4 | 1 | Official SDK [CLM-016]; few agent frameworks **[ASM]**; highest rewrite cost |

Performance (C4) does not decide anything here. The network has 4 agents, so per-call overhead hardly matters next to model or scripted-policy latency **[ASM]**.

### 3b. Agent framework for the reference network
**Hard filters:**
1. Tools are reached over MCP by URL or command, so the proxy can be put in front by configuration alone.
2. The framework has no built-in tools or provider-hosted MCP that would go around the proxy.
3. It is maintained.
4. Drills can run reproducibly without a paid model.

| Framework | MCP by URL [claim] | Bypass risk | Maintained | Scripted model, no LLM | A2A | Verdict |
|---|---|---|---|---|---|---|
| **Pydantic AI 2.77.0** | yes, `MCPToolset(url)` / stdio [CLM-019] | low | yes [CLM-017] | **yes: TestModel / FunctionModel, `ALLOW_MODEL_REQUESTS=False`** [CLM-018] | server-side only, through external fasta2a | **chosen** |
| OpenAI Agents SDK 0.26.0 | yes, StreamableHttp(url) [CLM-021] | `HostedMCPTool` runs on OpenAI's side, so it must not be used [CLM-021] | yes | not documented (needs a custom Model or a stub endpoint) | no | second framework for PROP-004 (PROP-008) |
| Google ADK 2.15.1 | yes, McpToolset (research run, VER-010) | low | yes | not documented | **yes, Python, both directions** [CLM-022] | best fit if the bus becomes A2A (PROP-006) |
| CrewAI 1.15.45 | yes, `mcps` (research run, VER-010) | in-crew delegation | yes | not documented | **yes, both directions** [CLM-023] | A2A alternative |
| LangGraph 1.2.24 | yes, through adapters | graph state passed in-process | yes | GenericFakeChatModel, needs a subclass | server side only | heavier; no advantage |
| MS Agent Framework 1.26.0 | yes | — | yes | not checked | pre-release package | Ollama "MCP Tools ❌" (research run, VER-010); A2A is pre-release |
| AutoGen | — | — | **archived, no security fixes** [CLM-024] | — | — | excluded |
| smolagents 1.26.0 | yes | **CodeAgent executes Python locally** | about 6 months since the last release | not checked | no | excluded |
| Claude Agent SDK | yes | **built-in Read/Write/Bash tools** [CLM-028] | yes | no; Anthropic API key and paid use | no | excluded (bypass risk; paid service) |
| No framework | — | — | — | — | — | **violates REQ-012** |

### 3c. How inter-agent messages reach Causeway (the bus)
The two agents disagreed here. The research-analyst preferred an A2A HTTP bus with ADK or CrewAI. The architect preferred a mailbox MCP server.

| Option | For | Against |
|---|---|---|
| **B3: mailbox MCP server behind the proxy.** `send_message` / `read_inbox` are ordinary tool calls. | One interception path, so identity, leases, logging, taint and escrow are built once. Messages become ordinary read/write events, so one causal graph covers both. Works with any framework, so the second framework needs only configuration. Fewest components for about 3 days. | It is our own convention, not a standard wire protocol, so the "networks you did not write" story is weaker. Judges may not read it as the "shared message bus" (ASM-008). Agents must be woken to read their inbox (the runner does this). |
| B2: each agent its own process, talking A2A over HTTP, with an A2A-aware proxy | A standard protocol (A2A 1.0.0, Linux Foundation [CLM-027]); realistic; ADK and CrewAI support it natively [CLM-022, CLM-023] | A second protocol to proxy and log. The proxy probably has to rewrite agent-card URLs (HYP from research). Concurrent processes make seeded replay hard. ADK and CrewAI document no scripted model. Most build time. |
| B1: the framework's own in-process handoffs | No setup | The bus can't see messages without hooks inside the agents, which breaks CST-no-agent-modification. Every framework passes messages in-process by default (HYP-007), and this ties the bus to one framework. |

## 4. Decision
1. **DEC-005: language and SDK.** Python 3.13, with the official MCP Python SDK `mcp` 2.x as the base for the gateway. Each component (gateway, reference network, optional second network) gets its own virtualenv with exact pinned versions, so each framework's own `mcp` version requirement cannot clash with the gateway's [CLM: MS Agent Framework requires `mcp>=2.2,<3`].
2. **DEC-006: framework.**
   - The reference network uses **Pydantic AI**.
   - Agents get only MCP tools that point at the Causeway proxy: no framework built-in tools and no provider-hosted MCP.
   - Drills use scripted `FunctionModel` policies, so they are seeded and need no API key.
   - A real LLM is an optional live mode, switched by configuration. Its provider is undecided (ASM-009), and no paid service is used without user approval.
3. **DEC-007: bus and identity.**
   - Inter-agent messages are calls to a **mailbox MCP server behind the same proxy** (B3).
   - Agent identity and lease come from per-agent connection configuration, not from tool arguments: a per-agent endpoint path, or a bearer token where the framework supports headers.
   - Revocation invalidates that endpoint or token.

**How the proxy is built is deliberately not decided.** It is either FastMCP `create_proxy` with `on_call_tool` middleware [CLM-025, CLM-026] or a hand-written pass-through on `mcp`. The spike (TASK-108) settles it, because whether middleware fires for proxied tools is unverified (HYP-005).

## 5. Trade-offs we accept
- B3 is less "standard" than A2A. We accept that for one interception path and reproducible replay inside about 3 days. A2A stays open as an adapter on the bus interface (PROP-006, with ADK or CrewAI as the second network) once the core works.
- Scripted drill policies make the injected-invoice fault partly staged. We disclose this with the results (REQ-017), and if a provider is approved we show at least one live-model run (PROP-007).
- Pydantic AI and the MCP SDK change quickly: pydantic-ai 2.77.0 is its 77th 2.x release, and `mcp` 2.x is a rework of 1.x [CLM-015, CLM-017]. We pin exact versions and accept upgrade work.

## 6. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Proxy middleware does not fire for proxied tools (HYP-005) | Spike first; fall back to a hand-written proxy on `mcp`, about +0.5 day by the architect's estimate **[ASM]** |
| FunctionModel with MCPToolset doesn't run end to end without a key (HYP-004) | Spike; fall back to a scripted OpenAI-compatible stub endpoint (this also suits a second framework) |
| Messages or state changes go around the proxy | MCP-only tools; a drill asserts that every state change matches a proxy event (HYP-006) |
| Pre-images can't be seen for opaque tool calls | Settled in TASK-103/104: tool servers write through COMP-state-store, or the proxy reads before each write using a declared key map (open question) |
| Schedule: about 3 days left (CLM-001, a claim) | The spike is capped at 1 day; follow the CLM-010 MVP order; second framework and A2A are extras |
| Judges reject the mailbox as the bus (ASM-008) | Ask mentors early (mentoring 3–7 Dec, a claim); keep the bus interface (IF-bus) so an A2A adapter can be added |
| Dependency churn | Pinned requirements files per component; spike records exact versions |

## 7. Open questions (need a team or user answer)
1. Which LLM provider and budget may be used for live mode, the demo and the finale (ASM-009)? Is local Ollama acceptable?
2. Team languages and operating systems? Only one Windows machine has been observed (FACT-011).
3. Will mentors accept the mailbox MCP server as the "shared message bus" (ASM-008)?
4. Pre-image strategy for the tool servers (TASK-103/104).
5. The real prototyping deadline: CLM-001 and CLM-002 dates are claims (CTR-001 is resolved only between those claims).
6. Approval to download and install pinned packages for the spike (`mcp`, `pydantic-ai-slim[mcp]`, and `fastmcp` if needed). Installing packages counts as a download and needs explicit approval.

## 8. Verification
- **VER-011 (decision process):** the evaluation commands and both agents' outputs. Both independently found the same version numbers.
- **TASK-108 spike (blocks TASK-102/104/105), done when one recorded command shows, on Windows, with no API key:**
  - a FunctionModel Pydantic AI agent calls a tool through the proxy;
  - the proxy log shows the agent identity taken from configuration;
  - one tool-server write and one mailbox send/read appear as write/read events.

  That command and its output become a VER- item. If it fails, this ADR is revisited (HYP-004..006).
