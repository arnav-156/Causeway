"""TASK-321 (audit F-5): a workdir that already holds a run is refused, so old state, alerts and approvals cannot leak
into a new run and its scores."""
from pathlib import Path

import pytest

from causeway.serve import build

CONFIG = Path(__file__).resolve().parents[1] / "network/config.json"


def test_fresh_workdir_builds_and_a_reused_one_is_refused(tmp_path):
    gw, agents = build(CONFIG, tmp_path / "run")
    assert agents and gw.store.read("vendor/V42")["iban"] == "DE00 1111"
    gw.store.close()
    gw.log.close()
    with pytest.raises(SystemExit, match="already holds a run"):
        build(CONFIG, tmp_path / "run")


def test_stray_alerts_file_alone_is_enough_to_refuse(tmp_path):
    (tmp_path / "alerts.jsonl").write_text('{"seq": 7, "rule": "x"}\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="alerts.jsonl"):
        build(CONFIG, tmp_path)
