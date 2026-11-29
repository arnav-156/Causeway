"""TASK-303: the results write-up must match the recorded drill data (REQ-017, GOAL-measured)."""
import json
import re
from pathlib import Path

from causeway.scoring import results_tables, summary_table

ROOT = Path(__file__).resolve().parents[1]
DOC = (ROOT / "docs/RESULTS.md").read_text(encoding="utf-8")
ROWS = json.loads((ROOT / "docs/results/postfix-2026-11-29.json").read_text())  # current system (after PROP-011)
BASELINE = (json.loads((ROOT / "docs/results/matrix-2026-11-29.json").read_text())
            + json.loads((ROOT / "docs/results/unseen-2026-11-29.json").read_text()))  # recorded before the fix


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


def test_before_fix_block_matches_the_recorded_baseline():
    caught = {r["fault"] for r in BASELINE if r["strategy"] == "causeway" and r["detected"]}
    block = DOC.split("<!-- baseline:begin -->")[1].split("<!-- baseline:end -->")[0].strip()
    assert block == summary_table([r for r in BASELINE if r["fault"] in caught],
                                  "Before the PROP-011 fix: the 5 faults the detectors caught").strip()


def test_the_fix_changed_only_what_it_targets():
    before = {(r["fault"], r["strategy"]): r for r in BASELINE}
    after = {(r["fault"], r["strategy"]): r for r in ROWS}
    fields = ("detected", "residual", "honest_lost", "attribution_correct", "money_to_bad")
    changed = [k for k in after if any(after[k][f] != before[k][f] for f in fields)]
    assert changed == [("U2-split-invoice", "causeway")]
    assert (before[changed[0]]["honest_lost"], after[changed[0]]["honest_lost"]) == (4, 2)
