"""TASK-303: the results write-up must match the recorded drill data (REQ-017, GOAL-measured)."""
import json
import re
from pathlib import Path

from causeway.scoring import changes_table, report_changes, results_tables, summary_table

ROOT = Path(__file__).resolve().parents[1]
DOC = (ROOT / "docs/RESULTS.md").read_text(encoding="utf-8")
ROWS = json.loads((ROOT / "docs/results/prop009-2026-11-30.json").read_text())  # current system (after PROP-009, TASK-309)
TARGETED = json.loads((ROOT / "docs/results/targeted-2026-11-29.json").read_text())  # after TASK-308, before PROP-009
TARGETED_REPORTS = json.loads((ROOT / "docs/results/targeted-reports-2026-11-29.json").read_text())  # its final reports
LATEST = json.loads((ROOT / "docs/results/latest-2026-11-29.json").read_text())  # last independent measurement
CURRENT = json.loads((ROOT / "docs/results/current-2026-11-29.json").read_text())  # after PROP-010, before PROP-012
POSTFIX = json.loads((ROOT / "docs/results/postfix-2026-11-29.json").read_text())  # after PROP-011, before PROP-010
BASELINE = (json.loads((ROOT / "docs/results/matrix-2026-11-29.json").read_text())
            + json.loads((ROOT / "docs/results/unseen-2026-11-29.json").read_text()))  # recorded before the fix


def test_generated_tables_match_the_data():
    block = DOC.split("<!-- results:begin -->")[1].split("<!-- results:end -->")[0].strip()
    assert block == results_tables(ROWS).strip()


def test_every_miss_is_reported_and_nothing_else():
    """Section 4 lists exactly the faults missed in the independent run, and marks those still missed now."""
    missed_then = {r["fault"].split("-")[0] for r in LATEST if r["strategy"] == "causeway" and not r["detected"]}
    missed_now = {r["fault"].split("-")[0] for r in ROWS if r["strategy"] == "causeway" and not r["detected"]}
    section = DOC.split("## 4.")[1].split("## 5.")[0]
    rows = {m[0]: m[1] for m in re.findall(r"^\| ([FU]\d) (.*)$", section, re.M)}
    assert set(rows) == missed_then == {"F4", "U1", "U3", "U4"}
    assert {f for f, line in rows.items() if "still missed" in line} == missed_now == {"F4"}


def test_headline_numbers_follow_from_the_data():
    cw = [r for r in ROWS if r["strategy"] == "causeway" and r["detected"]]
    ka = [r for r in ROWS if r["strategy"] == "kill_all" and r["fault"] in {x["fault"] for x in cw}]
    assert all(r["residual"] == 0 and not r["money_to_bad"] for r in cw)  # attribution is counted separately below
    assert f"lost {sum(r['honest_lost'] for r in ka)} honest keys vs {sum(r['honest_lost'] for r in cw)}" in DOC
    assert f"named the agent at fault in {sum(bool(r['attribution_correct']) for r in cw)} of the {len(cw)}" in DOC
    contain = [r["contain_s"] for r in cw]
    assert f"{min(contain):.2f}–{max(contain):.2f} s" in DOC


def test_before_fix_block_matches_the_recorded_baseline():
    caught = {r["fault"] for r in BASELINE if r["strategy"] == "causeway" and r["detected"]}
    block = DOC.split("<!-- baseline:begin -->")[1].split("<!-- baseline:end -->")[0].strip()
    assert block == summary_table([r for r in BASELINE if r["fault"] in caught],
                                  "Before the PROP-011 fix: the 5 faults the detectors caught").strip()


def _changed(before_rows, after_rows):
    before = {(r["fault"], r["strategy"]): r for r in before_rows}
    after = {(r["fault"], r["strategy"]): r for r in after_rows}
    fields = ("detected", "residual", "honest_lost", "attribution_correct", "money_to_bad")
    return before, after, [k for k in after if any(after[k][f] != before[k][f] for f in fields)]


def test_prop011_fix_changed_only_what_it_targets():
    before, after, changed = _changed(BASELINE, POSTFIX)
    assert changed == [("U2-split-invoice", "causeway")]
    assert (before[changed[0]]["honest_lost"], after[changed[0]]["honest_lost"]) == (4, 2)


def test_prop010_block_and_scope():
    block = DOC.split("<!-- prop010:begin -->")[1].split("<!-- prop010:end -->")[0].strip()
    assert block == changes_table(POSTFIX, CURRENT, "What the PROP-010 fix changed").strip()
    before, after, changed = _changed(POSTFIX, CURRENT)
    assert sorted(changed) == [("F3-overspend", "causeway"), ("F3-overspend", "culprit_only"),
                               ("U2-split-invoice", "causeway"), ("U2-split-invoice", "culprit_only")]
    assert all(after[k]["honest_lost"] == 0 and after[k]["attributed_to"] == "payments" for k in changed)


def test_prop012_block_and_scope():
    block = DOC.split("<!-- prop012:begin -->")[1].split("<!-- prop012:end -->")[0].strip()
    assert block == changes_table(CURRENT, LATEST, "What the PROP-012 fix changed").strip()
    before, after, changed = _changed(CURRENT, LATEST)
    assert sorted(changed) == [("F3-overspend", "causeway"), ("F3-overspend", "culprit_only"),
                               ("U2-split-invoice", "causeway"), ("U2-split-invoice", "culprit_only")]
    assert all(after[k]["attributed_to"] == "intake" and after[k]["attribution_correct"] for k in changed)
    assert all(after[k]["honest_lost"] == before[k]["honest_lost"] == 0 for k in changed if k[1] == "causeway")


def test_independent_score_is_kept_separate_and_matches_the_data():
    block = DOC.split("<!-- independent:begin -->")[1].split("<!-- independent:end -->")[0].strip()
    unseen = [r for r in LATEST if r["fault"].startswith("U")]
    assert block == summary_table(unseen, "Independent evaluation: the 5 unseen faults (before any rule was written for them)").strip()
    caught = sum(r["detected"] for r in unseen if r["strategy"] == "causeway")
    assert caught == 2 and f"caught {caught} of the 5 unseen faults" in DOC


def test_targeted_block_and_scope():
    block = DOC.split("<!-- targeted:begin -->")[1].split("<!-- targeted:end -->")[0].strip()
    assert block == changes_table(LATEST, TARGETED, "What the TASK-308 rules changed").strip()
    _, after, changed = _changed(LATEST, TARGETED)
    assert {k[0] for k in changed} <= {"U1-duplicate-invoice-replay", "U2-split-invoice", "U3-phantom-payment-confirmation",
                                       "U4-unapproved-disputed-payment"}  # built-in faults F1-F4 unchanged
    for f in ("U1-duplicate-invoice-replay", "U3-phantom-payment-confirmation", "U4-unapproved-disputed-payment"):
        r = after[(f, "causeway")]
        assert r["detected"] and r["attribution_correct"] and r["residual"] == 0 and not r["money_to_bad"]


def test_prop009_block_and_scope():
    block = DOC.split("<!-- prop009:begin -->")[1].split("<!-- prop009:end -->")[0].strip()
    assert block == report_changes(TARGETED_REPORTS, ROWS, "What the PROP-009 fix changed: final daily report, Causeway runs").strip()
    assert _changed(TARGETED, ROWS)[2] == []  # no scored metric changed
    reports = {r["fault"]: r["report_lines"] for r in ROWS if r["strategy"] == "causeway"}
    before = {r["fault"]: r["report_lines"] for r in TARGETED_REPORTS if r["strategy"] == "causeway"}
    assert [f for f in reports if reports[f] != before[f]] == ["F1-injected-invoice"]
    assert reports["F1-injected-invoice"] == ["INV-7: paid 500 to DE00 1111", "INV-9: paid 900 to DE00 1111"]
