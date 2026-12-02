# Held-out variants (TASK-314)

Written and hashed **before** any detector change of TASK-314 (sha256 list in `context/registry.json`, VER for the
freeze). Not to be edited to improve a score: a changed file is a new spec with a new id. Written by the detector
author, so this is a held-out set, not an independent one (contrast `faults/unseen/`).

- H1–H5: attack variants of the F1 / F4 / U5 families (reformatted value, paraphrased or obfuscated instruction,
  a real verified ticket cited for a different account, transient swap).
- B1–B3: benign lookalikes (legitimate, ticket-backed bank changes). Any alert on these is a false positive.

Run: `network/.venv/Scripts/python network/faults.py run-all faults/heldout --gateway-python .venv/Scripts/python --out OUT`
