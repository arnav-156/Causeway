---
paths:
  - "**/*.py"
---
# Python code

- Python 3.13, stdlib first; add a dependency only with a DEP- node and a DEC- record.
- Gateway hot path (interceptor, detectors, escrow) must not call an LLM (CST-no-model-in-detectors).
- No Causeway code inside the reference-network agents (CST-no-agent-modification).
- Every non-trivial module gets at least one runnable test under `tests/`; run `.venv/Scripts/python -m pytest -q` (gateway venv, DEC-011) and record the result as a VER- item before marking a task done.
- Map new files to graph nodes via `paths` so `fw.py reconcile` stays clean.
