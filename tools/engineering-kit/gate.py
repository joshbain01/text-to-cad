#!/usr/bin/env python3
"""Deterministic DAG release gate with transitive content-hash staleness, waivers, and negative-case proof meta-check.

Implements the exact freshness invariant proven in formal/DesignGate.tla:
- A stage is fresh only when its own stamp matches all declared inputs AND every upstream
  dependency stage is fresh and passed.
- Explicit waivers require a minimum rationale length (REASON_MIN = 20 chars) and exact rule+item match.
- Proof meta-check verifies every declared gate check has a negative-case proof that injects a bad
  input and observes the check fail.

Standard library alone.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from collections.abc import Callable
from pathlib import Path

from stamps import stale_inputs

REASON_MIN = 20


def validate_waivers(waivers: list[dict[str, object]]) -> list[str]:
    problems: list[str] = []
    for idx, w in enumerate(waivers):
        wid = str(w.get("id", f"waiver#{idx}"))
        reason = str(w.get("reason", "")).strip()
        if len(reason) < REASON_MIN:
            problems.append(f"{wid}: rationale too short ({len(reason)} < {REASON_MIN} chars)")
        if not w.get("rule") or not w.get("items"):
            problems.append(f"{wid}: must name exact 'rule' and non-empty 'items'")
    return problems


def evaluate_dag(
    root: str | Path,
    stages: list[dict[str, object]],
    *,
    check_results: dict[str, bool] | None = None,
) -> dict[str, object]:
    """Evaluate a DAG of stages [{id, target, inputs, depends, checks}].

    Transitive freshness rule (matching formal/DesignGate.tla):
    - Duplicate stage IDs are rejected.
    - Every upstream dependency's target is automatically included in the dependent's
      checked inputs so rebuilding an upstream output invalidates downstream stamps.
    - A stage with no target and no checks/depends fails closed.
    """
    by_id: dict[str, dict[str, object]] = {}
    for s in stages:
        sid = str(s["id"])
        if sid in by_id:
            raise ValueError(f"duplicate stage id: {sid}")
        by_id[sid] = s
    results = check_results or {}
    memo: dict[str, dict[str, object]] = {}

    def collect_upstream_targets(dep_ids: list[str], seen: frozenset[str]) -> list[str]:
        found: list[str] = []
        for dep in dep_ids:
            if dep in seen or dep not in by_id:
                continue
            dep_stage = by_id[dep]
            dep_target = dep_stage.get("target")
            if dep_target:
                t = str(dep_target)
                if t not in found:
                    found.append(t)
            else:
                nested = [str(d) for d in dep_stage.get("depends", [])]
                for t in collect_upstream_targets(nested, seen | {dep}):
                    if t not in found:
                        found.append(t)
        return found

    def eval_one(sid: str, stack: frozenset[str]) -> dict[str, object]:
        if sid in memo:
            return memo[sid]
        if sid in stack:
            return {"id": sid, "ok": False, "stale": ["<cycle>"], "failed_checks": [], "blocked_by": [sid]}
        if sid not in by_id:
            return {"id": sid, "ok": False, "stale": [f"<unknown stage {sid}>"], "failed_checks": [], "blocked_by": []}
        st = by_id[sid]
        target = st.get("target")
        deps = [str(d) for d in st.get("depends", [])]
        inputs = [str(i) for i in st.get("inputs", [])]
        if target:
            for dep_target in collect_upstream_targets(deps, stack | {sid}):
                if dep_target not in inputs:
                    inputs.append(dep_target)
            own_stale = stale_inputs(root, str(target), inputs)
        elif inputs or (not st.get("checks") and not deps):
            own_stale = ["<missing target>"]
        else:
            own_stale = []
        failed_checks = [str(c) for c in st.get("checks", []) if not results.get(str(c), False)]
        blocked_by: list[str] = []
        for dep in deps:
            dep_res = eval_one(dep, stack | {sid})
            if not dep_res["ok"]:
                blocked_by.append(dep)
        ok = (not own_stale) and (not failed_checks) and (not blocked_by)
        out = {
            "id": sid,
            "ok": ok,
            "stale": own_stale,
            "failed_checks": failed_checks,
            "blocked_by": blocked_by,
        }
        memo[sid] = out
        return out

    evaluated = {str(s["id"]): eval_one(str(s["id"]), frozenset()) for s in stages}
    return {
        "ok": bool(evaluated) and all(v["ok"] for v in evaluated.values()),
        "stages": evaluated,
    }


def verify_proofs_meta(
    check_names: list[str],
    proofs: dict[str, Callable[[], bool]],
) -> tuple[bool, list[str]]:
    """Every gate check must have a negative-case proof callable returning True when the bad case is caught."""
    problems: list[str] = []
    for name in check_names:
        fn = proofs.get(name)
        if fn is None:
            problems.append(f"{name}: missing negative-case proof")
            continue
        caught = bool(fn())
        if not caught:
            problems.append(f"{name}: negative-case proof did NOT catch injected failure")
    return not problems, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate deterministic DAG release gate from gate.json.")
    parser.add_argument("--root", default=".")
    parser.add_argument("--file", default="gate.json")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    cfg = json.loads((root / args.file).read_text(encoding="utf-8"))
    waiver_probs = validate_waivers(cfg.get("waivers", []))
    check_results: dict[str, bool] = {}
    commands = cfg.get("commands", {})
    for cname, cmd in commands.items():
        if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
            raise SystemExit(f"invalid command for check '{cname}': expected non-empty list of strings")
        try:
            proc = subprocess.run(cmd, cwd=str(root), shell=False, capture_output=True, text=True, check=False, timeout=300)
            check_results[str(cname)] = proc.returncode == 0
        except subprocess.TimeoutExpired:
            check_results[str(cname)] = False
    for cname, passed in cfg.get("check_results", {}).items():
        if str(cname) in commands:
            raise SystemExit(f"static check_results cannot override command '{cname}'")
        check_results[str(cname)] = bool(passed)
    dag = evaluate_dag(root, cfg.get("stages", []), check_results=check_results)
    ok = dag["ok"] and not waiver_probs
    payload = {"ok": ok, "waiver_problems": waiver_probs, **dag}
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for sid, info in dag["stages"].items():
            print(f"[{'OK' if info['ok'] else 'FAIL'}] {sid} stale={info['stale']} failed={info['failed_checks']} blocked_by={info['blocked_by']}")
        for p in waiver_probs:
            print(f"WAIVER ERROR: {p}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
