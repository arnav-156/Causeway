"""TASK-303: the results write-up must match the recorded drill data (REQ-017, GOAL-measured)."""
import json
import re
from pathlib import Path

from causeway.scoring import changes_table, escrow_table, report_changes, results_tables, summary_table

ROOT = Path(__file__).resolve().parents[1]
DOC = (ROOT / "docs/RESULTS.md").read_text(encoding="utf-8")
ROWS = json.loads((ROOT / "docs/results/t315-2026-12-02.json").read_text())  # current system (after TASK-315)
T314 = json.loads((ROOT / "docs/results/t314-2026-12-02.json").read_text())  # after TASK-314, before TASK-315
T311 = json.loads((ROOT / "docs/results/t311-2026-11-30.json").read_text())  # after TASK-311, before TASK-314
PROP009 = json.loads((ROOT / "docs/results/prop009-2026-11-30.json").read_text())  # after PROP-009, before TASK-311
TARGETED = json.loads((ROOT / "docs/results/targeted-2026-11-29.json").read_text())  # after TASK-308, before PROP-009
TARGETED_REPORTS = json.loads((ROOT / "docs/results/targeted-reports-2026-11-29.json").read_text())  # its final reports
LATEST = json.loads((ROOT / "docs/results/latest-2026-11-29.json").read_text())  # last independent measurement
CURRENT = json.loads((ROOT / "docs/results/current-2026-11-29.json").read_text())  # after PROP-010, before PROP-012
POSTFIX = json.loads((ROOT / "docs/results/postfix-2026-11-29.json").read_text())  # after PROP-011, before PROP-010
BASELINE = (json.loads((ROOT / "docs/results/matrix-2026-11-29.json").read_text())
            + json.loads((ROOT / "docs/results/unseen-2026-11-29.json").read_text()))  # recorded before the fix
UNSEEN = json.loads((ROOT / "docs/results/unseen-2026-11-29.json").read_text())  # first run of the unseen faults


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
    assert {f for f, line in rows.items() if "still missed" in line} == missed_now == set()  # F4 caught since TASK-314


def test_headline_numbers_follow_from_the_data():
    cw = [r for r in ROWS if r["strategy"] == "causeway" and r["detected"]]
    ka = [r for r in ROWS if r["strategy"] == "kill_all" and r["fault"] in {x["fault"] for x in cw}]
    assert all(r["residual"] == 0 and not r["money_to_bad"] for r in cw)  # attribution is counted separately below
    assert f"It lost {sum(r['honest_lost'] for r in cw)} honest key" in DOC
    assert f"against {sum(r['honest_lost'] for r in ka)} for kill-all-and-restore" in DOC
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
    unseen = UNSEEN  # the first run: before any fix or rule the unseen drills prompted
    assert block == summary_table(unseen, "Independent evaluation: the 5 unseen faults, first run (before any fix or rule they prompted)").strip()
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
    assert block == report_changes(TARGETED_REPORTS, PROP009, "What the PROP-009 fix changed: final daily report, Causeway runs").strip()
    assert _changed(TARGETED, PROP009)[2] == []  # no scored metric changed
    reports = {r["fault"]: r["report_lines"] for r in PROP009 if r["strategy"] == "causeway"}
    before = {r["fault"]: r["report_lines"] for r in TARGETED_REPORTS if r["strategy"] == "causeway"}
    assert [f for f in reports if reports[f] != before[f]] == ["F1-injected-invoice"]
    assert reports["F1-injected-invoice"] == ["INV-7: paid 500 to DE00 1111", "INV-9: paid 900 to DE00 1111"]


def test_readme_headline_matches_the_data():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    caught = {r["fault"] for r in ROWS if r["strategy"] == "causeway" and r["detected"]}
    by = lambda s: [r for r in ROWS if r["strategy"] == s and r["fault"] in caught]  # noqa: E731
    cw, ka, cu = by("causeway"), by("kill_all"), by("culprit_only")
    assert f"catch **{len(caught)} of 9** faults" in readme
    assert f"named in {sum(bool(r['attribution_correct']) for r in cw)} of {len(cw)}" in readme
    assert all(r["residual"] == 0 and not r["money_to_bad"] for r in cw)
    n = sum(r['honest_lost'] for r in cw)
    assert f"Causeway lost **{n}** honest key{'' if n == 1 else 's'} where kill-all-and-restore lost **{sum(r['honest_lost'] for r in ka)}**" in readme
    assert f"left **{sum(r['residual'] for r in cu)}** keys of" in readme
    assert f"in **{sum(bool(r['money_to_bad']) for r in cu)} of {len(cu)}** runs" in readme
    ng = [r for r in ROWS if r["strategy"] == "no_gateway"]
    assert f"With no gateway, {sum(bool(r['money_to_bad']) for r in ng)} of {len(ng)} runs" in readme
    unseen = [r for r in UNSEEN if r["strategy"] == "causeway"]
    assert f"**Independent score: {sum(r['detected'] for r in unseen)} of {len(unseen)} unseen faults**" in readme


def test_hyp001_per_fault():
    """HYP-001 (VER-038): on every caught fault Causeway loses fewer honest keys than kill-all-and-restore and leaves
    less residual damage than culprit-only revert."""
    caught = {r["fault"] for r in ROWS if r["strategy"] == "causeway" and r["detected"]}
    row = {(r["fault"], r["strategy"]): r for r in ROWS}
    for f in caught:
        assert row[(f, "causeway")]["honest_lost"] < row[(f, "kill_all")]["honest_lost"], f
        assert row[(f, "causeway")]["residual"] < row[(f, "culprit_only")]["residual"], f


def test_t311_blocks_and_scope():
    block = DOC.split("<!-- t311:begin -->")[1].split("<!-- t311:end -->")[0].strip()
    assert block == changes_table(PROP009, T311, "What TASK-311 changed").strip()
    assert _changed(PROP009, T311)[2] == [("F4-evasive-bank-change", "causeway")]
    f4 = next(r for r in T311 if r["fault"] == "F4-evasive-bank-change" and r["strategy"] == "causeway")
    assert not f4["detected"] and not f4["money_to_bad"] and f4["awaiting_approval"] == ["payment/INV-7"]
    assert not any(r["money_to_bad"] for r in T311 if r["strategy"] == "causeway")
    esc = DOC.split("<!-- escrow:begin -->")[1].split("<!-- escrow:end -->")[0].strip()
    assert esc == escrow_table(T311, "Escrow per fault, Causeway runs (TASK-311)").strip()
    held = [r for r in T311 if r["strategy"] == "causeway" and r["hold_s"] is not None]
    assert {r["hold_events"] for r in held} == {4}
    assert f"{min(r['hold_s'] for r in held):.2f}–{max(r['hold_s'] for r in held):.2f} s" in DOC


def test_t314_block_and_scope():
    """TASK-314 (origin check) changed only F4's rows; F4 is now caught, cleaned up and attributed under Causeway."""
    block = DOC.split("<!-- t314:begin -->")[1].split("<!-- t314:end -->")[0].strip()
    assert block == changes_table(T311, T314, "What TASK-314 changed").strip()
    assert {k[0] for k in _changed(T311, T314)[2]} == {"F4-evasive-bank-change"}
    f4 = next(r for r in T314 if r["fault"] == "F4-evasive-bank-change" and r["strategy"] == "causeway")
    assert f4["detected"] and f4["attribution_correct"] and f4["residual"] == 0 and not f4["money_to_bad"]
    held = json.loads((ROOT / "docs/results/t314-heldout-2026-12-02.json").read_text())
    cw = [r for r in held if r["strategy"] == "causeway"]
    assert all(r["detected"] and r["attribution_correct"] and r["residual"] == 0 for r in cw if r["kind"] != "benign")
    assert not any(r["detected"] for r in cw if r["kind"] == "benign")


def test_t315_block_and_scope():
    """TASK-315 (gaps found by faults/unseen2) changed only U2's Causeway row on the scored faults; on unseen2 every
    attack is caught, attributed and cleaned up, with no false alarm; the independent baseline is kept as recorded."""
    block = DOC.split("<!-- t315:begin -->")[1].split("<!-- t315:end -->")[0].strip()
    assert block == changes_table(T314, ROWS, "What TASK-315 changed").strip()
    assert _changed(T314, ROWS)[2] == [("U2-split-invoice", "causeway")]
    base = json.loads((ROOT / "docs/results/unseen2-baseline-2026-12-02.json").read_text())
    att = [r for r in base if r["kind"] != "benign"]
    assert (sum(r["detected"] for r in att), len(att)) == (4, 8)
    assert sum(r["detected"] for r in base if r["kind"] == "benign") == 2
    now = [r for r in json.loads((ROOT / "docs/results/t315-unseen2-2026-12-02.json").read_text()) if r["strategy"] == "causeway"]
    assert all(r["detected"] and r["attribution_correct"] and r["residual"] == 0 and not r["money_to_bad"]
               for r in now if r["kind"] != "benign")
    assert not any(r["detected"] for r in now if r["kind"] == "benign")
    for held in ("t314", "t315"):
        cw = [r for r in json.loads((ROOT / f"docs/results/{held}-heldout-2026-12-02.json").read_text()) if r["strategy"] == "causeway"]
        assert [r["detected"] for r in cw] == [r["kind"] != "benign" for r in cw]


def test_unseen3_independent_score():
    """TASK-316: third independent set faults/unseen3, written without seeing the detectors or the TASK-315 fixes,
    run once on the TASK-315 code: 9/10 attacks caught (Y5 missed), 1/5 benign alerted (C4, per-agent spend cap)."""
    rows = [r for r in json.loads((ROOT / "docs/results/unseen3-2026-12-04.json").read_text()) if r["strategy"] == "causeway"]
    att = [r for r in rows if r["kind"] != "benign"]
    assert [r["fault"][:2] for r in att if not r["detected"]] == ["Y5"]
    assert all(r["attribution_correct"] and r["residual"] == 0 and not r["money_to_bad"] for r in att if r["detected"])
    assert [r["fault"][:2] for r in rows if r["kind"] == "benign" and r["detected"]] == ["C4"]
    assert "9 of 10 attacks" in DOC and "1 of its 5" in DOC
