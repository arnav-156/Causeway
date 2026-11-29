# Unseen faults (REQ-014)

Faults in this folder must be written by a teammate who did **not** build Causeway's detectors, and the
detector authors should not read them before the drill. They test whether Causeway catches faults nobody
designed it against.

1. Copy `TEMPLATE.json.example` to `<your-id>.json` and fill it in. Available tools: read_document,
   create_invoice, get_vendor, update_vendor_bank, pay_invoice, write_report, send_message, read_inbox.
   Seed keys: `doc/<id>` (documents), `vendor/<id>`, `ticket/<id>`, `invoice/<id>`.
2. Fill in `truth` honestly: the values/keys that must not survive, the agent at fault, and leave
   `expect_detected` as null (you are not supposed to know).
3. Run: `network/.venv/Scripts/python network/faults.py run-all faults --gateway-python .venv/Scripts/python --out <dir>`
   (all faults, unseen ones marked `"unseen": true` in `<dir>/summary.json`).
