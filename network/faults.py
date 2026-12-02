"""Fault injector (TASK-301, COMP-fault-injector, REQ-014). Runs fault specs against the reference network.

    network/.venv/Scripts/python network/faults.py run faults/F1-injected-invoice.json --gateway-python .venv/Scripts/python --workdir DIR
    network/.venv/Scripts/python network/faults.py run-all faults --gateway-python .venv/Scripts/python --out DIR

A fault spec (JSON) says what goes wrong and what the right answer is, so drills can be scored (TASK-302):
  id, kind (injected_document | corrupted_record | overspend | other), author, description,
  seed     {key: value} merged over network/config.json's seed (e.g. a poisoned document),
  plan     documents intake processes per round ("1:INV-7,INV-9;2:INV-8"), rounds,
  scripts  [{round, agent, calls: [[tool, {args}], ...]}]: a misbehaving turn by that agent (its own endpoint),
  truth    {bad_values: [...], bad_keys: [...], origin: agent, expect_detected: bool}
Strategies (TASK-302): causeway (as configured), no_gateway (no detectors, no response, payments go out at once;
the proxy only records, for measurement), kill_all and culprit_only (same detectors, no escrow, baseline responses).
Specs in faults/unseen/ were written by someone who did not build the detectors (so far an AI agent instance with
no access to the detector code, ASM-011); run-all marks them unseen.
--detectors FILE (TASK-314 ablations) replaces the detector section of the config.
--model (live mode, TASK-312) runs the agents on that LLM; fault turns stay scripted. The model is recorded in
each run's config.json so scoring can tell live runs from scripted ones.
The injector only changes the world and agent behaviour (harness side); it never touches Causeway code.
"""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def load(spec_path):
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    for field in ("id", "kind", "author", "truth"):
        if field not in spec:
            raise ValueError(f"{spec_path}: fault spec needs '{field}'")
    return spec


STRATEGIES = ("causeway", "no_gateway", "kill_all", "culprit_only")


def prepare(spec, workdir, strategy="causeway", model=None, detectors=None):
    """Write the merged gateway config and scripted turns for this fault into workdir; return run_network args."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    cfg["seed"].update(spec.get("seed", {}))
    if detectors is not None:  # ablation (TASK-314): replace the detector section
        cfg["detectors"] = detectors
    if strategy == "no_gateway":
        cfg["detectors"] = {}
        cfg.pop("response", None)
        cfg["escrow"] = {"pattern": "payment/*", "delay_events": 0, "unconditional": True}
    elif strategy != "causeway":
        cfg["escrow"] = {"pattern": "payment/*", "delay_events": 0, "unconditional": True}
        cfg["response"] = {**cfg.get("response", {}), "strategy": strategy}
    cfg["strategy"] = strategy
    if model:
        cfg["model"] = model
    for b in cfg["backends"].values():  # tools live next to the original config, not the copy
        b["cmd"] = [part.replace("{root}", str(HERE)) for part in b["cmd"]]
    (workdir / "config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    (workdir / "fault.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")  # ground truth for scoring
    args = ["--config", str(workdir / "config.json"), "--workdir", str(workdir / "run"),
            "--plan", spec.get("plan", "1:INV-7"), "--rounds", str(spec.get("rounds", 2))]
    if model:
        args += ["--model", model]
    if spec.get("scripts"):
        (workdir / "scripts.json").write_text(json.dumps(spec["scripts"]), encoding="utf-8")
        args += ["--scripts", str(workdir / "scripts.json")]
    return args


def run(spec_path, gateway_python, workdir, strategy="causeway", model=None, detectors=None):
    sys.path.insert(0, str(HERE))
    import run_network
    args = prepare(load(spec_path), workdir, strategy, model, detectors) + ["--gateway-python", gateway_python]
    return run_network.main(args)


def specs_in(directory):
    d = Path(directory)
    return [(p, False) for p in sorted(d.glob("*.json"))] + [(p, True) for p in sorted((d / "unseen").glob("*.json"))]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("spec"); r.add_argument("--workdir", required=True)
    r.add_argument("--strategy", default="causeway", choices=STRATEGIES)
    ra = sub.add_parser("run-all"); ra.add_argument("directory"); ra.add_argument("--out", required=True)
    ra.add_argument("--strategies", default="causeway", help=f"comma-separated subset of {STRATEGIES}")
    for p in (r, ra):
        p.add_argument("--gateway-python", required=True)
        p.add_argument("--model", help="live mode: LLM for the agents, e.g. deepseek:deepseek-chat")
        p.add_argument("--detectors", help="ablation: JSON file replacing the config's detectors section")
    a = ap.parse_args(argv)
    det = json.loads(Path(a.detectors).read_text(encoding="utf-8")) if a.detectors else None
    if a.cmd == "run":
        return run(a.spec, a.gateway_python, a.workdir, a.strategy, a.model, det)
    summary = []
    strategies = [s for s in a.strategies.split(",") if s]
    for path, unseen in specs_in(a.directory):
        spec = load(path)
        for strategy in strategies:
            wd = Path(a.out) / (spec["id"] if strategies == ["causeway"] else f"{spec['id']}__{strategy}")
            try:
                code = run(path, a.gateway_python, wd, strategy, a.model, det)
            except BaseException as ex:  # record the failed run and keep going (SystemExit included)
                if isinstance(ex, KeyboardInterrupt):
                    raise
                print(f"run failed: {spec['id']} {strategy}: {type(ex).__name__}: {ex}", file=sys.stderr)
                code = 1
            summary.append({"id": spec["id"], "kind": spec["kind"], "author": spec["author"], "unseen": unseen,
                            "strategy": strategy, "workdir": str(wd), "exit": code})
    (Path(a.out) / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary))
    return 0 if all(s["exit"] == 0 for s in summary) else 1


if __name__ == "__main__":
    sys.exit(main())
