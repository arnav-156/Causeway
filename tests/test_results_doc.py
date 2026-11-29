"""TASK-303: the results write-up must match the recorded drill data (REQ-017, GOAL-measured)."""
import json
import re
from pathlib import Path

from causeway.scoring import results_tables

ROOT = Path(__file__).resolve().parents[1]
DOC = (ROOT / "docs/RESULTS.md").read_text(encoding="utf-8")
ROWS = (json.loads((ROOT / "docs/results/matrix-2026-11-29.json").read_text())
        + json.loads((ROOT / "docs/results/unseen-2026-11-29.json").read_text()))


def test_generated_tables_match_the_data():
    block = DOC.split("<!-- results:begin -->")[1].split("<!-- results:end -->")[0].strip()
    assert block == results_tables(ROWS).strip()


def test_every_miss_is_reported_and_nothing_else():
    missed = {r["fault"].split("-")[0] for r in ROWS if r["strategy"] == "causeway" and not r["detected"]}
    section = DOC.split("## 4.")[1].split("## 5.")[0]
    reported = set(re.findall(r"^\| ([FU]\d) ", section, re.M))
    assert reported == missed == {"F4", "U1", "U3", "U4"}


def test_headline_numbers_follow_from_the_data():
    cw = [r for r in ROWS if r["strategy"] == "causeway" and r["detected"]]
    ka = [r for r in ROWS if r["strategy"] == "kill_all" and r["fault"] in {x["fault"] for x in cw}]
    assert all(r["residual"] == 0 and not r["money_to_bad"] and r["attribution_correct"] for r in cw)
    assert f"({sum(r['honest_lost'] for r in ka)} keys vs {sum(r['honest_lost'] for r in cw)})" in DOC
    contain = [r["contain_s"] for r in cw]
    assert f"{min(contain):.2f}–{max(contain):.2f} s" in DOC
