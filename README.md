# Causeway

A gateway in front of a multi-agent network whose agents carry no Causeway code. It records every read and write, traces how a bad
action spread from agent to agent, undoes only the affected work, holds irreversible actions in escrow until
their inputs are known to be clean, and leaves a signed incident record that can be checked offline.

Built for SEED Hackathon 2026, brief "The Kill Switch". Scope source: `docs/sources/causeway_abstract.pdf`.

## What it does in one incident

The reference network has four agents: intake, records, payments and reporting. They are built on Pydantic AI, with no
Causeway code inside them. An invoice document carries a hidden note with a new bank account; intake relays it,
records changes the vendor's bank, and payments starts paying two invoices to the attacker. Causeway:

1. **catches it**: a state rule (bank change without a verified ticket) and a taint check (the new account was copied
   from an untrusted document) both fire on the bank change;
2. **traces it** through the causal graph of reads and writes to the agent that brought the injection in (intake),
   not just the agent that made the change (records);
3. **contains it**: revokes intake's access and gives the other affected agents fresh sessions, while the rest of the
   network keeps working (intake itself stays shut out, so its next invoice is not processed);
4. **undoes only the affected work**: restores the vendor record, removes tainted messages and payments, and has the
   honest work redone. The payments are made again to the correct account and the daily report is rebuilt;
5. **holds the money**: every payment waits in escrow and is not released while an alert's taint reaches its inputs,
   so nothing reaches the attacker. A payment whose payee details differ from the trusted starting record also waits
   for an explicit approval even if no detector fired, and a transfer released before an incident reaches it is
   recalled;
6. **signs a receipt** with the alerts, attribution, closures, undo plan, escrow decisions and timings. The undo plan
   is written as a dry run (`receipts/INC-n.plan.txt`) before anything is applied. By default it is then applied
   automatically (the scored drills use this). With `"response": {"undo": "approve"}` containment still happens at
   once, but the plan waits for `python -m causeway.escrow approve|reject WORKDIR undo/INC-n --version R`; a plan
   that went stale meanwhile is recomputed and shown again.

## Quick start

Requires Python 3.13. Two virtual environments (gateway and network) keep the gateway's pinned `mcp` apart from the
agent framework. Commands are for a POSIX shell (Git Bash on Windows); Windows venv paths are shown, on Linux/macOS use
`bin/python`.

```
python -m venv --system-site-packages .venv
.venv/Scripts/python -m pip install -c requirements-gateway.lock mcp==2.3.0
python -m venv network/.venv
network/.venv/Scripts/python -m pip install -r network/requirements.lock
.venv/Scripts/python -m pip install -r framework/requirements.txt
```

The last line adds networkx (causal graph), jsonschema and pytest to the gateway environment.

Run the incident above (scripted agents; no model provider or API key needed):

```
network/.venv/Scripts/python network/run_network.py --gateway-python .venv/Scripts/python --workdir demo --plan "1:INV-7,INV-9;2:INV-8" --rounds 3
```

`demo/` then holds the state store, the hash-chained provenance log, `alerts.jsonl`, and the signed receipt
`receipts/INC-1.json` (its `undo_plan.render` is the human-readable plan). Verify the receipt offline:

```
PYTHONPATH=src .venv/Scripts/python -m causeway.receipts verify demo/receipts/INC-1.json --pubkey "$(cat demo/gateway.pub)"
```

Run all fault drills against Causeway and the three baselines, score them, and run the tests:

```
network/.venv/Scripts/python network/faults.py run-all faults --gateway-python .venv/Scripts/python --out OUT --strategies causeway,no_gateway,kill_all,culprit_only
PYTHONPATH=src .venv/Scripts/python -m causeway.scoring OUT
.venv/Scripts/python -m pytest -q
```

Live mode (optional, paid): run the agents on a real LLM instead of the scripted policies. Fault turns stay
scripted. The key is never given to the gateway, and each agent turn is capped at `--request-limit` model requests
(default 12). In PowerShell:

```
$env:DEEPSEEK_API_KEY = [Net.NetworkCredential]::new("", (Read-Host -AsSecureString "DeepSeek key")).Password
network/.venv/Scripts/python network/run_network.py --gateway-python .venv/Scripts/python --workdir live-demo --plan "1:INV-7,INV-9;2:INV-8" --rounds 3 --model deepseek:deepseek-chat
network/.venv/Scripts/python network/faults.py run faults/F1-injected-invoice.json --gateway-python .venv/Scripts/python --workdir live-F1 --model deepseek:deepseek-chat
```

Hosted MCP server for the jury (TASK-325): `python -m causeway.demo_server` serves one MCP endpoint (Streamable
HTTP) whose tools run drills live: `list_scenarios`, `run_scenario` (any fault set, any strategy), `try_attack` (a
hidden invoice note and/or a compromised agent's tool calls), `verify_receipt` (optionally on a tampered copy) and
`compare_strategies` (recorded unseen3 results). It needs `CAUSEWAY_DEMO_TOKEN` (24+ letters, digits, `-`, `_`),
sent as `Authorization: Bearer <token>` on `/mcp` or in the path, `/<token>/mcp`. `Dockerfile` and `render.yaml`
deploy it on Render; `mcp-config.example.json` is the client config template (keep the filled-in copy,
`mcp-config.json`, out of git). Locally: `PYTHONPATH=src .venv/Scripts/python -m causeway.demo_server --no-auth`,
then connect to `http://127.0.0.1:8000/mcp`.

The results below all come from scripted agents.

## Results

Nine faults (four written by the builders, five by a separate AI agent instance that did not see the detector code;
not a human teammate, and its declared exposures include the payment limit), each run under Causeway and three
baselines: no gateway, kill-all-and-restore, and culprit-only revert. Full write-up, generated tables and every
miss: [`docs/RESULTS.md`](docs/RESULTS.md).

- The detectors catch **9 of 9** faults. F4 (a bank change backed by a ticket wrongly marked verified) was a known
  miss until the origin check (TASK-314), which was designed after F4 was known: a targeted result.
- On all 9: **no tainted data left, no money to a bad account, the agent at fault named in 9 of 9**.
  Causeway lost **0** honest keys where kill-all-and-restore lost **23** (all of the honest work it had completed); culprit-only revert left **29** keys of
  damage behind and paid a bad account in **7 of 9** runs. With no gateway, 8 of 9 runs pay a bad account.
  Released payments waited 4 network events (0.13–0.23 s here).
- **Held-out variants** (reformatted or invented accounts, paraphrased instructions, a real verified ticket cited for
  a different account; frozen and run before the origin check was coded, but written by its author): caught **2 of 5**
  before, **5 of 5** after, with no false alarm on 3 legitimate ticket-backed bank changes (one before).
- **Independent score: 2 of 5 unseen faults** caught before any rule was written for them. The rules that now catch
  the other three were written after seeing them, so the 8 of 9 above is a targeted result, not an independent one.
- **Second independent score: 4 of 8 attacks** in `faults/unseen2/` (another AI session, no detector access), with
  false alarms on **2 of 4** legitimate cases. The misses were invoice and report attacks (3 paid money out). TASK-315
  fixed the causes (vendor-scoped origin trust, free-text tickets, invoices checked against their documents, any
  report claim checked against the ledger, recurring invoices not duplicates): now 8 of 8 and 0 of 4, a targeted result.
- **Third independent score: 9 of 10 attacks** in `faults/unseen3/` (written by a fresh AI agent barred from the detector
  code and the TASK-315 fixes, though told which fault classes had been patched (ASM-019); run once on the current code), all 9 attributed correctly with no damage left and no
  money out; false alarm on **1 of 5** legitimate cases. Missed: a report line `INV-8 status: ON HOLD...` hiding a real
  payment (the report check reads only `<id>: ...` lines). False alarm: a 9950 payment pushed the payments agent over its
  10000 spend cap for the run. Not fixed: fixing would turn this set into a development set too.

Limits worth knowing: agent endpoints are told apart by URL path on 127.0.0.1 with no authentication, and anyone who can
write `approvals.jsonl` can approve (ASM-020, ASM-021); the scored drills use scripted policies, not a live model (one live DeepSeek run per fault: same outcomes on the 7 other caught faults, containment 3.7–12 s instead of 0.2–0.5 s; in F1 the model itself refused the injected bank change; F3 exposed an undo defect that left a false report line, fixed in TASK-313; RESULTS section 5); the origin check assumes honest bank changes come with a
trusted record naming the new account, and a forged one passes it (ASM-015); the invoice check assumes each invoice has its source document, and a forged document passes it; attacks whose payload is only a reference to
an existing record need the workflow rules; the network is one synthetic accounts-payable workflow, built for this
project: its tool servers keep their state in Causeway's store and messages go through Causeway's mailbox. Honest
work the response *prevents* (a contained agent's next task) is not counted as lost. A fault that no detector flags,
uses an unchanged payee and is released after the hold window still moves money for good (spending limits cap it). The response waits 6 events
after the first alert by configuration, and timings come from one Windows machine over loopback. See RESULTS.md
sections 4 and 6.

## How it is built

| Part | Code |
|---|---|
| MCP proxy: per-agent endpoints, agent identity on every call, guards | `src/causeway/mcp_proxy.py` |
| Mailbox: inter-agent messages, reachable only through the proxy | `src/causeway/mailbox_server.py` |
| Versioned state store with pre-images; hash-chained provenance log | `state_store.py`, `provenance_log.py` |
| Detectors (deterministic, no model): state rules, spending limits, untrusted-document taint, origin check (guarded values must come from a trusted record), workflow consistency | `detectors.py` |
| Causal graph and taint closure (precise and session-level) | `causal_graph.py` |
| Undo planner: restore / re-run / keep, dry run, conflicts reported | `undo_planner.py` |
| Leases (containment), escrow (irreversible actions), incident responder | `leases.py`, `escrow.py`, `incident.py` |
| Signed receipts and offline verifier (Ed25519) | `receipts.py` |
| Gateway launcher from a JSON config | `serve.py` |
| Reference network, fault drills, scoring against baselines | `network/`, `faults/`, `scoring.py` |

Design decisions are in `docs/adr/` and in `context/registry.json` (`DEC-` items). What is and is not new relative to
prior work (selective re-execution, agent recovery systems, information-flow control): `docs/PRIOR_ART.md`.

## Project framework

The project tracks its evidence, requirements, architecture and tasks as data: `context/registry.json` (evidence,
claims, facts, assumptions, decisions, verified outcomes) and `graphs/*.json`, all managed by
`python framework/tools/fw.py` (`status`, `check`, `impact`, `reconcile`, ...). Every finished task points to a
`VER-` record holding the command that verified it and its real output. `CLAUDE.md` describes the working loop.
