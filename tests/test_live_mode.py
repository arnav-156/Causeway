"""TASK-312: live mode. Agents can run on a real LLM (--model); API keys never reach the gateway process.

The end-to-end check uses Pydantic AI's built-in 'test' model (no network, no cost): it proves model-driven
tool calls go through the gateway and get logged, not that any particular LLM follows the workflow.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "network"))
import run_network  # noqa: E402

from causeway.provenance_log import ProvenanceLog  # noqa: E402

NET_PY = next((p for p in (ROOT / "network/.venv/Scripts/python.exe", ROOT / "network/.venv/bin/python") if p.exists()), None)


class Stop(Exception):
    pass


def test_api_keys_never_reach_the_gateway(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "not-a-real-key")
    seen = {}

    def fake_popen(cmd, env, cwd):
        seen.update(env)
        raise Stop

    monkeypatch.setattr(run_network.subprocess, "Popen", fake_popen)
    with pytest.raises(Stop):
        run_network.main(["--gateway-python", sys.executable, "--workdir", str(tmp_path), "--model", "deepseek:deepseek-chat"])
    assert seen and not any(k.endswith("_API_KEY") for k in seen)


@pytest.mark.skipif(NET_PY is None, reason="network venv missing (see CLAUDE.md)")
def test_live_agents_act_through_the_gateway(tmp_path):
    r = subprocess.run([str(NET_PY), str(ROOT / "network/run_network.py"), "--gateway-python", sys.executable,
                        "--workdir", str(tmp_path), "--model", "test", "--rounds", "1"],
                       capture_output=True, text=True, timeout=300, cwd=ROOT)
    assert r.returncode == 0, r.stderr[-2000:]
    assert {o["agent"] for o in json.loads(r.stdout.splitlines()[-1])} == {"intake", "records", "payments", "reporting"}
    log = ProvenanceLog(str(tmp_path / "provenance.db"))
    try:
        agents = {e.agent for e in log.events() if e.tool not in ("issue_lease", "revoke_lease")}
    finally:
        log.close()
    assert {"intake", "records", "payments", "reporting"} <= agents  # every agent's model-chosen calls were logged
