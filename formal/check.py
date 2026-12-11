#!/usr/bin/env python3
"""Exhaustive explicit-state BFS verifier and statechart generator for formal/*.tla.

Mirrors the exact transition relations and invariants of:
- formal/EngineSupervisor.tla (packages/cad/src/cad_server/engine/supervisor.py)
- formal/McpSessions.tla      (packages/cad/src/cad_mcp/shim.py + cad_server/mcp/http.py)
- formal/DesignGate.tla       (tools/engineering-kit/{stamps,gate}.py)

For every model:
1. Runs Fixed=False and asserts the exact predicted bug invariant fails with a shortest BFS trace.
2. Runs Fixed=True and asserts every reachable state satisfies every invariant with zero deadlocks.
3. Optionally writes Mermaid (`formal/statecharts.mmd`) and an interactive HTML statechart
   (`formal/statechart.html`) using plain-language reader labels.

Standard library alone.
"""

from __future__ import annotations

import argparse
import html
import json
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

FORMAL_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class ModelSpec:
    name: str
    title: str
    code_refs: tuple[str, ...]
    expected_bug_invariant: str
    init: Callable[[bool], tuple]
    step: Callable[[tuple, bool], Iterable[tuple[str, tuple]]]
    invariants: Callable[[tuple], dict[str, bool]]
    label: Callable[[tuple], str]
    group: Callable[[tuple], str]
    step_label: Callable[[str], str]


def _supervisor_init(_fixed: bool) -> tuple:
    # (table=(k1,k2,k3), starting=frozenset, live=frozenset, stopped=bool)
    return (("none", "none", "none"), frozenset(), frozenset(), False)


def _supervisor_step(state: tuple, fixed: bool) -> Iterable[tuple[str, tuple]]:
    table, starting, live, stopped = state
    cap = 2
    occupied = sum(1 for v in table if v != "none") + len(starting)
    if stopped and not starting:
        yield ("Done", state)
        return
    for idx in range(3):
        if not stopped and table[idx] == "none" and idx not in starting and occupied < cap:
            yield (f"StartLaunch(k{idx+1})", (table, starting | {idx}, live | {idx}, False))
        if idx in starting:
            new_starting = starting - {idx}
            if stopped:
                new_live = (live - {idx}) if fixed else live
                yield (f"FinishLaunch(k{idx+1})", (table, new_starting, new_live, True))
            else:
                new_table = table[:idx] + ("leased",) + table[idx + 1 :]
                yield (f"FinishLaunch(k{idx+1})", (new_table, new_starting, live, False))
        if not stopped and table[idx] == "idle":
            yield (f"LeaseExisting(k{idx+1})", (table[:idx] + ("leased",) + table[idx + 1 :], starting, live, False))
            yield (f"EvictIdle(k{idx+1})", (table[:idx] + ("none",) + table[idx + 1 :], starting, live - {idx}, False))
        if not stopped and table[idx] == "leased":
            yield (f"Release(k{idx+1})", (table[:idx] + ("idle",) + table[idx + 1 :], starting, live, False))
    if not stopped:
        if fixed:
            new_live: frozenset[int] = frozenset()
        else:
            in_table = {i for i, v in enumerate(table) if v != "none"}
            new_live = live - in_table
        yield ("StopSupervisor", (("none", "none", "none"), starting, new_live, True))


def _supervisor_invariants(state: tuple) -> dict[str, bool]:
    table, starting, live, stopped = state
    occupied = sum(1 for v in table if v != "none") + len(starting)
    return {
        "CapBound": occupied <= 2,
        "TableMatchesLive": all(i in live for i, v in enumerate(table) if v != "none"),
        "NoOrphanAfterStop": (not (stopped and not starting)) or (len(live) == 0),
    }


def _supervisor_label(state: tuple) -> str:
    table, starting, live, stopped = state
    leased = sum(1 for v in table if v == "leased")
    idle = sum(1 for v in table if v == "idle")
    if stopped:
        if starting:
            return "Stopping (spawn in flight)"
        if live:
            return "Stopped with leaked child"
        return "Stopped cleanly"
    if starting and leased:
        return "Busy and launching"
    if starting:
        return "Launching worker"
    if leased == 2:
        return "At worker cap (2 leased)"
    if leased == 1 and idle == 1:
        return "1 leased, 1 warm idle"
    if leased == 1:
        return "1 leased"
    if idle > 0:
        return "Warm idle workers"
    return "Empty supervisor"


def _supervisor_group(state: tuple) -> str:
    _table, starting, live, stopped = state
    if stopped:
        return "error" if (not starting and live) else "stopped"
    return "launching" if starting else "active"


def _supervisor_step_label(action: str) -> str:
    if action.startswith("StartLaunch"):
        return "start worker launch"
    if action.startswith("FinishLaunch"):
        return "worker finishes startup"
    if action.startswith("LeaseExisting"):
        return "reuse idle worker"
    if action.startswith("Release"):
        return "release worker"
    if action.startswith("EvictIdle"):
        return "evict idle worker"
    if action == "StopSupervisor":
        return "stop supervisor"
    return "stay stopped"


def _mcp_init(_fixed: bool) -> tuple:
    # (serverSession, proxySession, reopening, wStates=(w1,w2), opensForEpoch)
    return (0, 1, False, ("idle", "idle"), 0)


def _mcp_step(state: tuple, fixed: bool) -> Iterable[tuple[str, tuple]]:
    server, proxy, reopening, wstates, opens = state
    if all(w == "done" for w in wstates):
        yield ("Done", state)
        return
    for i in range(2):
        w = wstates[i]
        if w == "idle" and server == 0 and proxy == 1:
            yield (f"HitStale404(w{i+1})", (server, proxy, reopening, wstates[:i] + ("saw404",) + wstates[i + 1 :], opens))
        elif w == "idle" and proxy > 1 and proxy == server:
            yield (f"UseFreshSession(w{i+1})", (server, proxy, reopening, wstates[:i] + ("done",) + wstates[i + 1 :], opens))
        elif w == "saw404":
            if proxy != 1:
                yield (f"BeginReopen(w{i+1})", (server, proxy, reopening, wstates[:i] + ("done",) + wstates[i + 1 :], opens))
            elif fixed and reopening:
                yield (f"BeginReopen(w{i+1})", (server, proxy, reopening, wstates[:i] + ("waiting",) + wstates[i + 1 :], opens))
            else:
                new_reopening = True if fixed else reopening
                yield (f"BeginReopen(w{i+1})", (server, proxy, new_reopening, wstates[:i] + ("opening",) + wstates[i + 1 :], opens))
        elif w == "opening":
            new_opens = opens + 1
            new_sess = 1 + new_opens
            yield (
                f"FinishReopen(w{i+1})",
                (new_sess, new_sess, False, wstates[:i] + ("done",) + wstates[i + 1 :], new_opens),
            )
        elif w == "waiting" and not reopening:
            yield (f"WakeWaiter(w{i+1})", (server, proxy, reopening, wstates[:i] + ("saw404",) + wstates[i + 1 :], opens))


def _mcp_invariants(state: tuple) -> dict[str, bool]:
    server, proxy, _reopening, wstates, opens = state
    all_done = all(w == "done" for w in wstates)
    return {
        "SingleFlightReopen": opens <= 1,
        "ConsistentProxy": (not all_done) or (proxy == server and server > 1),
    }


def _mcp_label(state: tuple) -> str:
    _server, _proxy, _reopening, wstates, opens = state
    if opens > 1:
        return "Duplicate session leaked"
    if all(w == "done" for w in wstates):
        return "Recovered on one new session"
    if "opening" in wstates and "waiting" in wstates:
        return "One reopening, peer waiting"
    if wstates.count("opening") == 2:
        return "Both workers opening"
    if "opening" in wstates:
        return "Reopening server session"
    if "saw404" in wstates:
        return "Stale 404 observed"
    return "Stale session cached"


def _mcp_group(state: tuple) -> str:
    _server, _proxy, _reopening, wstates, opens = state
    if opens > 1:
        return "error"
    if all(w == "done" for w in wstates):
        return "stopped"
    return "launching" if "opening" in wstates else "active"


def _mcp_step_label(action: str) -> str:
    if action.startswith("HitStale404"):
        return "request hits 404"
    if action.startswith("UseFreshSession"):
        return "use fresh session"
    if action.startswith("BeginReopen"):
        return "enter single-flight reopen"
    if action.startswith("FinishReopen"):
        return "new session opened"
    if action.startswith("WakeWaiter"):
        return "wake waiting caller"
    return "stay recovered"


def _gate_init(_fixed: bool) -> tuple:
    # (specVer, cadBuiltOn, verifyBuiltOn, verifyPassed, released)
    return (1, 0, 0, False, False)


def _gate_step(state: tuple, fixed: bool) -> Iterable[tuple[str, tuple]]:
    spec, cad, ver, passed, released = state
    if released:
        yield ("Done", state)
        return
    if spec == 1:
        yield ("EditSpec", (2, cad, ver, passed, False))
    yield ("RunCad", (spec, spec, ver, passed, False))
    if cad > 0:
        yield ("RunVerify", (spec, cad, cad, True, False))
    if passed:
        can_release = (cad == spec and ver == cad) if fixed else (ver > 0)
        if can_release:
            yield ("ApproveRelease", (spec, cad, ver, passed, True))


def _gate_invariants(state: tuple) -> dict[str, bool]:
    spec, cad, ver, passed, released = state
    return {
        "NoStaleRelease": (not released) or (passed and cad == spec and ver == spec),
    }


def _gate_label(state: tuple) -> str:
    spec, cad, ver, passed, released = state
    if released:
        return "Released on stale build" if (cad != spec or ver != spec) else "Released cleanly"
    if passed and cad == spec and ver == spec:
        return "Verified current"
    if passed:
        return "Verified stale build"
    if cad == spec and cad > 0:
        return "CAD built current"
    if cad > 0:
        return "CAD stale after spec edit"
    return "Spec edited" if spec > 1 else "Initial spec"


def _gate_group(state: tuple) -> str:
    spec, cad, ver, _passed, released = state
    if released:
        return "error" if (cad != spec or ver != spec) else "stopped"
    return "launching" if cad > 0 else "active"


def _gate_step_label(action: str) -> str:
    return {
        "EditSpec": "edit spec",
        "RunCad": "run CAD stage",
        "RunVerify": "run verify stage",
        "ApproveRelease": "approve release",
        "Done": "stay released",
    }[action]


MODELS: tuple[ModelSpec, ...] = (
    ModelSpec(
        name="EngineSupervisor",
        title="Engine Supervisor Process Lifecycle",
        code_refs=("packages/cad/src/cad_server/engine/supervisor.py",),
        expected_bug_invariant="NoOrphanAfterStop",
        init=_supervisor_init,
        step=_supervisor_step,
        invariants=_supervisor_invariants,
        label=_supervisor_label,
        group=_supervisor_group,
        step_label=_supervisor_step_label,
    ),
    ModelSpec(
        name="McpSessions",
        title="MCP Proxy Single-Flight Session Reopen",
        code_refs=(
            "packages/cad/src/cad_mcp/shim.py",
            "packages/cad/src/cad_server/mcp/http.py",
        ),
        expected_bug_invariant="SingleFlightReopen",
        init=_mcp_init,
        step=_mcp_step,
        invariants=_mcp_invariants,
        label=_mcp_label,
        group=_mcp_group,
        step_label=_mcp_step_label,
    ),
    ModelSpec(
        name="DesignGate",
        title="Deterministic Engineering Gate Staleness",
        code_refs=("tools/engineering-kit/stamps.py", "tools/engineering-kit/gate.py"),
        expected_bug_invariant="NoStaleRelease",
        init=_gate_init,
        step=_gate_step,
        invariants=_gate_invariants,
        label=_gate_label,
        group=_gate_group,
        step_label=_gate_step_label,
    ),
)


def explore(model: ModelSpec, *, fixed: bool) -> dict[str, object]:
    start = model.init(fixed)
    queue: deque[tuple] = deque([start])
    parent: dict[tuple, tuple[tuple | None, str | None]] = {start: (None, None)}
    edges: set[tuple[str, str, str]] = set()
    node_groups: dict[str, set[str]] = {}
    node_breaks: dict[str, set[str]] = {}
    violations: dict[str, list[dict[str, object]]] = {}
    deadlocks: list[tuple] = []

    def trace_of(node: tuple) -> list[dict[str, object]]:
        steps: list[dict[str, object]] = []
        cur: tuple | None = node
        while cur is not None:
            prev, action = parent[cur]
            steps.append({"action": action or "Init", "label": model.label(cur), "state": repr(cur)})
            cur = prev
        steps.reverse()
        return steps

    while queue:
        cur = queue.popleft()
        cur_label = model.label(cur)
        node_groups.setdefault(cur_label, set()).add(model.group(cur))
        inv_results = model.invariants(cur)
        for inv_name, holds in inv_results.items():
            if not holds:
                node_breaks.setdefault(cur_label, set()).add(inv_name)
                if inv_name not in violations:
                    violations[inv_name] = trace_of(cur)

        outgoing = list(model.step(cur, fixed))
        if not outgoing:
            deadlocks.append(cur)
        for action, nxt in outgoing:
            nxt_label = model.label(nxt)
            if nxt_label != cur_label:
                edges.add((cur_label, model.step_label(action), nxt_label))
            if nxt not in parent:
                parent[nxt] = (cur, action)
                queue.append(nxt)

    return {
        "model": model.name,
        "fixed": fixed,
        "distinct_states": len(parent),
        "deadlocks": len(deadlocks),
        "violations": violations,
        "start_label": model.label(start),
        "nodes": {k: sorted(v) for k, v in sorted(node_groups.items())},
        "breaks": {k: sorted(v) for k, v in sorted(node_breaks.items())},
        "edges": sorted(edges),
    }


def render_mermaid(result: dict[str, object]) -> str:
    ids: dict[str, str] = {}
    lines = ["stateDiagram-v2"]
    for idx, label in enumerate(result["nodes"].keys(), 1):
        nid = f"s{idx}"
        ids[label] = nid
        lines.append(f'    {nid}: "{label}"')
    lines.append(f'    [*] --> {ids[result["start_label"]]}')
    for src, step_lbl, dst in result["edges"]:
        lines.append(f"    {ids[src]} --> {ids[dst]}: {step_lbl}")
    for label, broken in result["breaks"].items():
        lines.append(f"    class {ids[label]} breaks")
    lines.append("    classDef breaks fill:#fee2e2,stroke:#dc2626,color:#991b1b,stroke-width:2px")
    return "\n".join(lines)


def write_charts(summary: list[dict[str, object]]) -> None:
    mmd_parts: list[str] = []
    html_cards: list[str] = []
    for entry in summary:
        name = entry["model"]
        title = entry["title"]
        bug_res = entry["bug"]
        fix_res = entry["fixed"]
        bug_mmd = render_mermaid(bug_res)
        fix_mmd = render_mermaid(fix_res)
        mmd_parts.append(f"%% === {name} (Fixed=TRUE, {fix_res['distinct_states']} states) ===\n{fix_mmd}\n")
        mmd_parts.append(f"%% === {name} (Fixed=FALSE bug proof, {bug_res['distinct_states']} states) ===\n{bug_mmd}\n")
        inv = entry["expected_bug_invariant"]
        trace = bug_res["violations"].get(inv, [])
        trace_html = "".join(
            f"<li><code>{html.escape(step['action'])}</code> &rarr; {html.escape(step['label'])}</li>"
            for step in trace
        )
        html_cards.append(
            f"""<section class="card">
  <h2>{html.escape(title)} (<code>{html.escape(name)}</code>)</h2>
  <p class="meta">Code: {', '.join(f'<code>{html.escape(r)}</code>' for r in entry['code_refs'])}
     &middot; Fixed states: <strong>{fix_res['distinct_states']}</strong> (0 violations, 0 deadlocks)
     &middot; Bug invariant caught: <strong>{html.escape(inv)}</strong></p>
  <div class="grid">
    <div><h3>Fixed Model (Verified)</h3><pre class="mermaid">{html.escape(fix_mmd)}</pre></div>
    <div><h3>Broken Variant (Shortest Counterexample)</h3><ol>{trace_html}</ol><pre class="mermaid">{html.escape(bug_mmd)}</pre></div>
  </div>
</section>"""
        )

    (FORMAL_DIR / "statecharts.mmd").write_text("\n".join(mmd_parts), encoding="utf-8")
    (FORMAL_DIR / "statechart.html").write_text(
        f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>text-to-cad Formal Statecharts</title>
  <style>
    body {{ font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 1120px; color: #0f172a; background: #f8fafc; }}
    .card {{ background: #fff; border: 1px solid #cbd5e1; border-radius: 10px; padding: 1.25rem 1.5rem; margin-bottom: 1.5rem; }}
    .meta {{ color: #475569; font-size: 0.92rem; }}
    .grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 1.25rem; }}
    pre.mermaid {{ background: #f1f5f9; border-radius: 8px; padding: 0.75rem; overflow-x: auto; font-size: 0.82rem; }}
    @media (max-width: 820px) {{ .grid {{ grid-template-columns: 1fr; }} }}
  </style>
</head>
<body>
  <h1>text-to-cad Formal Verification Statecharts</h1>
  <p>Generated deterministically by <code>python3 formal/check.py --write-charts</code>. Every broken model proves its invariant fails on a minimal trace; every fixed model exhaustively passes with zero violations and zero deadlocks.</p>
  {''.join(html_cards)}
</body>
</html>
""",
        encoding="utf-8",
    )


def verify_all(*, write_chart_files: bool = False) -> tuple[bool, list[dict[str, object]]]:
    summary: list[dict[str, object]] = []
    all_ok = True
    for model in MODELS:
        bug_res = explore(model, fixed=False)
        fix_res = explore(model, fixed=True)
        bug_caught = model.expected_bug_invariant in bug_res["violations"]
        fix_clean = (not fix_res["violations"]) and (fix_res["deadlocks"] == 0)
        ok = bug_caught and fix_clean
        if not ok:
            all_ok = False
        summary.append(
            {
                "model": model.name,
                "title": model.title,
                "code_refs": list(model.code_refs),
                "expected_bug_invariant": model.expected_bug_invariant,
                "bug_caught": bug_caught,
                "fixed_clean": fix_clean,
                "ok": ok,
                "bug": bug_res,
                "fixed": fix_res,
            }
        )
    if write_chart_files:
        write_charts(summary)
    return all_ok, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Exhaustively verify formal models and optionally render statecharts.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON summary.")
    parser.add_argument("--write-charts", action="store_true", help="Regenerate formal/statecharts.mmd and formal/statechart.html.")
    args = parser.parse_args(argv)
    ok, summary = verify_all(write_chart_files=args.write_charts)
    if args.json:
        print(json.dumps({"ok": ok, "models": summary}, indent=2, sort_keys=True))
    else:
        for entry in summary:
            inv = entry["expected_bug_invariant"]
            bug_len = len(entry["bug"]["violations"].get(inv, []))
            print(
                f"[{'OK' if entry['ok'] else 'FAIL'}] {entry['model']:18s} "
                f"bug({inv}): {'caught in ' + str(bug_len) + ' steps' if entry['bug_caught'] else 'MISSED'} | "
                f"fixed: {entry['fixed']['distinct_states']} states, "
                f"{len(entry['fixed']['violations'])} violations, {entry['fixed']['deadlocks']} deadlocks"
            )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
