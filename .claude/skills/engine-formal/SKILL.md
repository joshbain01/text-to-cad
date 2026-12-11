---
name: engine-formal
description: Model-check text-to-cad's concurrent engine supervisor, MCP proxy session reopen, and deterministic engineering gate with TLA+ (`formal/{EngineSupervisor,McpSessions,DesignGate}.tla`) and replay counterexamples against the real Python code. Use before and after changing `packages/cad/src/cad_server/engine/supervisor.py`, `packages/cad/src/cad_mcp/shim.py`, `packages/cad/src/cad_server/mcp/http.py`, or `tools/engineering-kit/{stamps,gate}.py`, or when investigating leaked worker processes, duplicate MCP sessions, or stale release gates.
---

# Engine & MCP Formal Verification

Checks the highest-risk concurrent state machines in `text-to-cad` across **every** reachable interleaving (not just hand-picked test orders), proves each broken variant fails its named invariant on a shortest trace, and replays those traces directly against the real code.

## Coverage Record

Last confirmed in sync with code at commit: `03f4d5682`

| Model | Covered Code | Property (Plain English) | Harm if Violated | Bounds / Assumptions |
| --- | --- | --- | --- | --- |
| `formal/EngineSupervisor.tla` | `packages/cad/src/cad_server/engine/supervisor.py` (`Supervisor.lease`, `_grant`, `release`, `stop`, `spawning`) | Worker count never exceeds `cap`, and no child process (including one still launching) survives `Supervisor.stop()`. | Orphaned `build123d` workers leak GiBs of RAM after engine shutdown. | `Keys = {k1, k2, k3}`, `Cap = 2`; assumes single-process `Supervisor.lock`. |
| `formal/McpSessions.tla` | `packages/cad/src/cad_mcp/shim.py` (`Proxy._reopen`, `Proxy._post`), `packages/cad/src/cad_server/mcp/http.py` (`Sessions.handle`) | Concurrent callers hitting `404` on the same expired session open at most one replacement session. | Duplicate sessions leak on the engine HTTP server and drop host state/views. | `Workers = {w1, w2}`, single expiry epoch; assumes HTTP `initialize` is atomic at the server. |
| `formal/DesignGate.tla` | `tools/engineering-kit/stamps.py`, `tools/engineering-kit/gate.py` | Release cannot be approved while any transitive upstream stage's content hash changed since verification. | Outdated CAD/STL/STEP artifacts ship as green after a spec edit. | Linear 3-stage pipeline `spec -> cad -> verify -> release`, 2 spec versions. |

What is **not** covered: OCCT geometry kernel crashes inside child processes, OS-level PID reuse, network packet corruption, and multi-host distributed locking.

## Run the Check

One command (runs zero-dependency exhaustive BFS verifier `formal/check.py`, plus TLC automatically whenever `java` + `tla2tools.jar` are installed):

```bash
PYTHON_BIN=python3.13 bash formal/run.sh
PYTHON_BIN=python3.13 bash scripts/test/test-global.sh tests/python/global/test_formal_replay.py
```

Regenerate human-readable Mermaid & interactive HTML statecharts after a model change:

```bash
python3.13 formal/check.py --write-charts
```

Inspect every TLA+ result and counterexample with the pstack `/statechart` skill so reviewers can read each state transition and shortest violation path in plain words without learning TLA+.

## Interpreting Failures

1. **Bug config (`*.cfg`, `Fixed = FALSE`) stops failing**: the invariant was weakened or the model lost the fault path. Restore the invariant — never weaken a rule to make a check pass.
2. **Fixed config (`*Fixed.cfg`, `Fixed = TRUE`) violates an invariant**:
   - First assume it is a **real bug** in the changed design.
   - Replay the shortest trace step by step in `tests/python/global/test_formal_replay.py` against the real Python class.
   - Only adjust the model if the replay proves the model took a transition the real code structurally cannot take.
3. **`test_formal_replay.py` fails while the model passes**: the real code drifted from the model (e.g., a lock or tracking set was removed). Fix the code or, if the behavior change is intentional, update the model and invariants together.

## Keeping in Sync

Check whether covered code changed since the sync commit:

```bash
git log --oneline 03f4d5682..HEAD -- \
  packages/cad/src/cad_server/engine/supervisor.py \
  packages/cad/src/cad_mcp/shim.py \
  packages/cad/src/cad_server/mcp/http.py \
  tools/engineering-kit/stamps.py \
  tools/engineering-kit/gate.py
```

Move the sync commit above forward **only** after confirming the `.tla` specs, `formal/check.py`, and `tests/python/global/test_formal_replay.py` match the code at the new commit and pass cleanly.
