"""CLI-level tests for fw.py state recovery (checkpoint / restore / status / resume), TASK-000 scope.

fw.py runs as a subprocess against a throwaway copy of the repo, so the real state is never touched.
Run: python -m pytest -q tests/test_state_cli.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
STATE = "state/execution_state.json"


@pytest.fixture
def root(tmp_path):
    # same copy as tests/test_framework.py::root
    skip = {".git", ".pytest_cache", "__pycache__"}
    for d in REPO.iterdir():  # every top-level directory: done tasks may own files anywhere
        if d.is_dir() and d.name not in skip and not d.name.startswith(".venv"):
            shutil.copytree(d, tmp_path / d.name, ignore=shutil.ignore_patterns(
                "__pycache__", "checkpoints", "reports", ".venv*", "proxy_events.jsonl"))
    for f in REPO.iterdir():  # every top-level file (CLAUDE.md, .gitignore, lock files owned by done tasks)
        if f.is_file():
            shutil.copy2(f, tmp_path / f.name)
    return tmp_path


def fw(root, *args):
    env = {k: v for k, v in os.environ.items() if k != "FW_ROOT"}  # never let an outer FW_ROOT point at the real repo
    return subprocess.run([sys.executable, str(root / "framework/tools/fw.py"), "--root", str(root), *args],
                          cwd=root, env=env, capture_output=True, text=True)


def ok(r):
    assert r.returncode == 0, f"exit {r.returncode}\nstdout:\n{r.stdout}\nstderr:\n{r.stderr}"
    return r


def state(root):
    return json.loads((root / STATE).read_text(encoding="utf-8"))


def no_traceback(r):
    assert "Traceback" not in r.stderr and "Traceback" not in r.stdout, r.stderr


# 1 ---------------------------------------------------------------- checkpoint

def test_checkpoint_creates_stamped_file_and_leaves_state_untouched(root):
    before = (root / STATE).read_bytes()
    r = ok(fw(root, "checkpoint", "--reason", "X"))
    files = list((root / "state/checkpoints").glob("*.json"))
    assert len(files) == 1
    assert re.fullmatch(r"\d{8}T\d{6}Z-X\.json", files[0].name), files[0].name
    assert files[0].name in r.stdout
    snap = json.loads(files[0].read_text(encoding="utf-8"))
    assert snap["reason"] == "X" and snap["state"] == json.loads(before)
    assert (root / STATE).read_bytes() == before


# 2 ---------------------------------------------------------------- restore by name

def test_restore_named_checkpoint_rebuilds_phase_and_current_task(root):
    ok(fw(root, "task", "TASK-101", "--status", "in_progress"))
    ok(fw(root, "state", "--phase", "PH-1"))
    alpha = Path(re.search(r"checkpoint: (\S+)", ok(fw(root, "checkpoint", "--reason", "alpha")).stdout).group(1))
    assert state(root)["phase"] == "PH-1" and state(root)["current_task"] == "TASK-101"

    # move on, and leave a NEWER checkpoint so restore must honour the name, not pick the newest
    ok(fw(root, "task", "TASK-102", "--status", "in_progress"))
    ok(fw(root, "state", "--phase", "PH-2"))
    ok(fw(root, "checkpoint", "--reason", "beta"))
    assert state(root)["phase"] == "PH-2" and state(root)["current_task"] == "TASK-102"

    r = ok(fw(root, "restore", alpha.stem))
    no_traceback(r)
    st = state(root)
    assert st["phase"] == "PH-1" and st["current_task"] == "TASK-101"
    assert "resume: SAFE" in r.stdout


# 3 ---------------------------------------------------------------- negative: unknown checkpoint

def test_restore_unknown_name_fails_and_leaves_state_unchanged(root):
    ok(fw(root, "checkpoint", "--reason", "real"))  # a usable checkpoint exists, just not under that name
    before = (root / STATE).read_bytes()
    r = fw(root, "restore", "no-such-name")
    assert r.returncode != 0
    no_traceback(r)
    assert "no usable checkpoint named no-such-name" in (r.stderr + r.stdout)
    assert (root / STATE).read_bytes() == before


# 4 ---------------------------------------------------------------- negative: corrupt state file

@pytest.mark.parametrize("cmd", ["status", "resume"])
def test_corrupt_state_exits_nonzero_without_traceback(root, cmd):
    (root / STATE).write_text("{bad", encoding="utf-8")
    r = fw(root, cmd)
    assert r.returncode != 0
    no_traceback(r)
    assert "not valid JSON" in (r.stdout + r.stderr)
    assert (root / STATE).read_text(encoding="utf-8") == "{bad"  # reporting must not overwrite it
