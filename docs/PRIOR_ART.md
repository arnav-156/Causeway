# Prior art for Causeway's mechanisms (TASK-314, 2026-12-02)

Web search on 2026-12-02 (sources below; READMEs and abstracts read, not full papers, and none of their numbers
re-run here). Purpose: decide what Causeway may claim as new.

## Closest systems

| System | What it does | Overlap with Causeway | Differs from Causeway |
|---|---|---|---|
| RETRO (OSDI 2010), Taser (SOSP 2005), WARP (OSDI 2012) | Intrusion recovery: record an action-history / dependency graph, roll back an attack's effects, selectively re-execute legitimate actions | Selective undo + re-execution over a dependency graph is **established** (15+ years) | OS / file-system / web-app level, not LLM agents; detection is external |
| agent-rewind ("Provenance All the Way Down") | Multi-agent LLM workflows: per-step (path, hash) read provenance; a step whose reads no longer verify is re-run; irreversible emails wait in an outbox, an effect gate holds actions that depend on untrusted input; bookings compensated | **Very close**: provenance-based selective recovery across agents, plus holding irreversible effects | Agents run inside its own engine (not a gateway in front of unmodified agents); detection is given to it; no signed records; per-step read hashes rather than conflict-aware undo of interleaved honest/tainted writes (not described) |
| Selective Revocation and Replay (memory-augmented agents) | Revokes persisted descendants of a compromised root, replays dirty writes, falls back to rollback | Selective revoke + replay after indirect prompt injection | Single-agent memory; detection given; no external-action handling |
| multiagent-failure-prop-recov (AgentDojo) | Fault propagation measurement; restart / verify-all / probing recovery; a commit gate re-derives pending writes | Propagation + selective invalidation + holding writes | Own harness; recovery by probing/verification |
| FIDES (Microsoft), CaMeL (Google DeepMind), RTBAS (CMU) | Information-flow control for agents: integrity/confidentiality labels on data, deterministic policies stop untrusted data reaching sensitive tool arguments | Causeway's taint check and TASK-314 origin check are IFC-style integrity checks on sensitive arguments | They act inside the planner/agent, preventively; Causeway infers flows from gateway logs after the fact and feeds them to undo |

## Consequences for Causeway's claims

- "Selective undo across agents" is **not new** (RETRO lineage; agent-rewind and selective-revocation for LLM
  agents). It must not be presented as the contribution.
- "Hold irreversible actions until inputs are known clean" is **not new** either (agent-rewind's effect gate, the
  commit gate of multiagent-failure-prop-recov; escrow in general).
- IFC on sensitive arguments is established (FIDES, CaMeL, RTBAS).
- What remains distinguishing, as **combination / engineering**, unverified as novel:
  1. all of it from a gateway in front of agents that carry no recovery code (MCP proxy), with detection included;
  2. conflict-aware undo that leaves honest/tainted interleavings to a human instead of guessing;
  3. attribution of the agent that let a value in, not only the one that acted;
  4. signed, offline-verifiable incident receipts.
  None of these was checked against every listed system's full paper; "first" or "novel" stays unclaimed.

## Sources

- RETRO: https://people.csail.mit.edu/nickolai/papers/kim-retro.pdf
- Taser: https://www.eecg.utoronto.ca/~ashvin/publications/sosp-2005.pdf
- Undo computing (WARP and others): https://css.csail.mit.edu/undo
- agent-rewind: https://github.com/Yitang233/agent-rewind
- Selective revocation and replay: https://github.com/aliuyar1234/selective-revocation-replay
- Failure propagation and recovery: https://github.com/HahhaNa/multiagent-failure-prop-recov
- FIDES: https://arxiv.org/pdf/2505.23643v2
- RTBAS: https://arxiv.org/html/2502.08966v2
- Agent provenance survey: https://arxiv.org/pdf/2606.04990
