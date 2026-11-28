#!/usr/bin/env python3
"""Claude Code hook entry point for the Causeway framework.

Usage (from .claude/settings.json): python fw_hook.py <event>
  session-start   print state + resume check (stdout becomes session context)
  pre-bash        deny destructive shell commands, ask before push/publish/deploy
  pre-edit        deny edits to pinned evidence and the append-only version log
  post-edit       validate context/graph/state edits, py_compile framework code
  pre-compact     write an execution-state checkpoint
  stop            block once if validation fails or artifacts are unsynced

Hook contract: JSON on stdin; exit 0 = proceed; exit 2 = block (stderr shown to Claude).
Never raises: an internal failure prints a warning and exits 0 so the session keeps working.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2]).resolve()
FW = [sys.executable, str(ROOT / "framework" / "tools" / "fw.py"), "--root", str(ROOT)]

# Denied outright. Patterns match anywhere in the command (covers chained commands).
DENY = [
    (r"\brm\s+(-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r|-r\s+-f|-f\s+-r|--recursive\s+--force|--force\s+--recursive)\b", "recursive force delete"),
    (r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*\s+.*\b(context|graphs|state|docs/sources|framework|\.claude|\.git)\b", "recursive delete of framework data"),
    (r"\bgit\s+push\b.*(--force\b|--force-with-lease\b|\s-f\b|\s\+\S)", "force push"),
    (r"\bgit\s+reset\s+--hard\b", "git reset --hard"),
    (r"\bgit\s+clean\s+-[a-zA-Z]*f", "git clean -f"),
    (r"\bgit\s+(checkout|restore)\s+(--\s+)?\.(\s|$)", "discard all working-tree changes"),
    (r"\bgit\s+branch\s+-D\b", "force branch delete"),
    (r"\bgit\s+filter-(branch|repo)\b", "history rewrite"),
    (r"\b(DROP\s+(TABLE|DATABASE|SCHEMA)|TRUNCATE\s+TABLE)\b", "destructive SQL"),
    (r"Remove-Item\b.*-Recurse", "recursive Remove-Item"),
    (r"\b(rmdir|rd)\s+/s\b", "recursive rmdir"),
    (r"\bdel\s+/[sq]\b", "recursive del"),
    (r"\b(mkfs|format\s+[a-zA-Z]:|diskpart)\b", "disk format"),
    (r"\bdd\s+if=", "raw disk write"),
    (r"(^|[;&|]\s*)(shutdown|reboot)\b", "power control"),
    (r">\s*\S*(context/registry\.json|graphs/\w+\.json|state/version_log\.jsonl)", "shell redirect over framework data"),
    (r"\bchmod\s+-R\s+777\b", "world-writable permissions"),
]
# Outward-facing or paid: require explicit user confirmation.
ASK = [
    (r"\bgit\s+push\b", "git push publishes commits"),
    (r"\b(npm|pnpm|yarn)\s+publish\b|\btwine\s+upload\b|\bgh\s+release\s+create\b", "package/release publish"),
    (r"\b(vercel|netlify|fly|heroku|firebase|gcloud|aws|az)\b.*\b(deploy|up|create)\b", "cloud deploy / paid resource"),
    (r"\bkubectl\s+(apply|delete)\b|\bterraform\s+(apply|destroy)\b", "infrastructure change"),
]
PROTECTED_EDIT = ["docs/sources/", "state/version_log.jsonl"]
VALIDATE_PREFIXES = ["context/", "graphs/", "state/execution_state.json", "framework/schemas/"]


def rel(path):
    try:
        p = Path(path)
        p = p if p.is_absolute() else ROOT / p
        return Path(os.path.normcase(p.resolve())).relative_to(os.path.normcase(ROOT)).as_posix()
    except (ValueError, OSError):
        return None


def fw(*args):
    r = subprocess.run(FW + list(args), capture_output=True, text=True, cwd=ROOT, timeout=60)
    return r.returncode, (r.stdout + r.stderr).strip()


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))
    return 0


def ask(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                             "permissionDecisionReason": reason}}))
    return 0


def pre_bash(data):
    cmd = (data.get("tool_input") or {}).get("command", "")
    for pat, why in DENY:
        if re.search(pat, cmd, re.IGNORECASE):
            return deny(f"Causeway guard: blocked {why}. Ask the user to run it themselves if it is really intended.")
    for pat, why in ASK:
        if re.search(pat, cmd, re.IGNORECASE):
            return ask(f"Causeway guard: {why}; needs explicit user confirmation.")
    return 0


def pre_edit(data):
    r = rel((data.get("tool_input") or {}).get("file_path", ""))
    if r and any(r == p.rstrip("/") or r.startswith(p) for p in PROTECTED_EDIT):
        return deny(f"Causeway guard: {r} is pinned evidence / append-only log. Register new evidence as a new file + EV- record instead.")
    return 0


def post_edit(data):
    r = rel((data.get("tool_input") or {}).get("file_path", ""))
    if not r:
        return 0
    if r.endswith(".py") and (r.startswith("framework/") or r.startswith(".claude/hooks/")):
        res = subprocess.run([sys.executable, "-m", "py_compile", str(ROOT / r)], capture_output=True, text=True)
        if res.returncode:
            print(json.dumps({"decision": "block", "reason": f"py_compile failed for {r}:\n{res.stderr[-1500:]}"}))
        return 0
    if any(r == p or r.startswith(p) for p in VALIDATE_PREFIXES):
        code, out = fw("check")
        if code:
            errs = "\n".join(l for l in out.splitlines() if l.startswith("ERROR"))[:3000]
            print(json.dumps({"decision": "block", "reason": f"fw.py check failed after editing {r}:\n{errs}"}))
    return 0


def session_start(data):
    code, out = fw("resume")
    _, status = fw("status")
    print("## Causeway framework state (from .claude/hooks/fw_hook.py)\n" + status + "\n" + out +
          "\nRead CLAUDE.md for the operating loop. Run `python framework/tools/fw.py resume` again if you change branches.")
    return 0


def pre_compact(data):
    code, out = fw("checkpoint", "--reason", "precompact")
    print(out)
    return 0


def stop(data):
    if data.get("stop_hook_active"):
        return 0  # already blocked once this turn; never loop
    code, out = fw("check", "--quiet")
    rep_path = ROOT / "state" / "reports" / "latest_check.json"
    rep = json.loads(rep_path.read_text(encoding="utf-8")) if rep_path.exists() else {"errors": ["no report"], "warnings": []}
    unsynced = [w for w in rep["warnings"] if "run fw.py sync" in w]
    if rep["errors"] or unsynced:
        msg = "\n".join((rep["errors"] + unsynced)[:20])
        print(f"Causeway framework is not consistent; fix or run `python framework/tools/fw.py sync`, "
              f"or tell the user why it is left as is:\n{msg}", file=sys.stderr)
        return 2
    return 0


HANDLERS = {"session-start": session_start, "pre-bash": pre_bash, "pre-edit": pre_edit, "post-edit": post_edit,
            "pre-compact": pre_compact, "stop": stop}

if __name__ == "__main__":
    try:
        raw = sys.stdin.read() if not sys.stdin.isatty() else ""
        payload = json.loads(raw) if raw.strip() else {}
        sys.exit(HANDLERS[sys.argv[1]](payload))
    except SystemExit:
        raise
    except Exception as ex:  # a broken hook must not wedge the session
        print(f"fw_hook warning: {type(ex).__name__}: {ex}", file=sys.stderr)
        sys.exit(0)
