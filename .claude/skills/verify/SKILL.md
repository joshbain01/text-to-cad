---
name: verify
description: Launch, check, and drive text-to-cad's real local engine, Streamable HTTP MCP transport, CLI surface, and formal/policy checks in an isolated scratch directory and capture durable proof artifacts. Use after changing packages/cad/, formal/, scripts/, or tools/, or before trusting a branch for CAD/MCP work.
---

# Verify `text-to-cad`

Drives the real `cad_server` daemon and Streamable HTTP MCP transport in a fully isolated scratch directory (`CAD_ENGINE_DIR`, `CAD_STATE_DIR`, `CAD_VIEWER_DIST`), never touching the user's running engine or state.

## Launch

`scripts/verify/cad_verify.py drive` starts an isolated `cad_server` daemon from an empty scratch dir (`tmp/verify/scratch/run-<id>/`), creates minimal verification scaffolding (`page/index.html` and `page/shell.html` when `_runtime/` is not built), waits for `cad.engine.client.request({'op': 'http'})` to return a live `127.0.0.1` URL and bearer token, and records the exact engine `pid` in `tmp/verify/scratch/run-<id>/manifest.json`.

Two verification runs can execute side by side safely because each run allocates its own `CAD_ENGINE_DIR`, `CAD_STATE_DIR`, and OS-assigned ephemeral HTTP port.

## Doctor

Run the read-only health check first whenever anything looks off:

```bash
python3.13 scripts/verify/cad_verify.py doctor --json
```

Verifies Python >= 3.11, `cad_server`/`cad_mcp`/`cad` imports, `formal/check.py`, whether `build123d` is installed (optional for MCP/HTTP/policy verification; required for geometry kernel renders), and whether any previous `--keep-running` verification instance is still alive.

## Drive

Run the end-to-end verification journey (launches isolated engine, executes real JSON-RPC 2.0 `initialize` -> `notifications/initialized` -> `tools/list` -> cross-origin `403` -> `DELETE` + stale `404` -> `formal/check.py`, writes proof, and tears down automatically):

```bash
python3.13 scripts/verify/cad_verify.py drive --json
```

To inspect without starting processes or writing files (verified to create zero files and open zero sockets):

```bash
python3.13 scripts/verify/cad_verify.py drive --dry-run --json
```

To keep the isolated engine alive between custom feature-map probes, pass `--keep-running --run-id <id>`, then tear it down explicitly with `cleanup --run-id <id>`.

Consult the maintained Feature Map before claiming full coverage: [features/README.md](features/README.md). Validate the map structure with:

```bash
python3.13 scripts/verify/cad_verify.py feature-map --check --json
```

## Evidence

Every `drive` run writes durable proof artifacts outside the scratch directory to:

```text
tmp/verify/evidence/<run-id>/evidence.json
tmp/verify/evidence/<run-id>/transcript.log
```

Proof standards:
- Drive real endpoints (`POST /mcp`, `DELETE /mcp`) and real process managers, never internal setters or test-only hooks.
- Capture both the request/action and the observed HTTP status/payload/side effects in `evidence.json` and `transcript.log`.
- Never weaken a journey when a precondition (such as `build123d` or `_runtime/`) is absent; record the exact missing precondition in the feature's `Gotchas` section.

## Cleanup

Tear down any lingering verification instances created with `--keep-running`:

```bash
python3.13 scripts/verify/cad_verify.py cleanup --json
```

`cleanup` stops/kills **only** the exact PIDs recorded in `tmp/verify/scratch/run-*/manifest.json` (never kills by process name) and deletes `tmp/verify/scratch/run-*`. Proof artifacts under `tmp/verify/evidence/` always survive cleanup.

## Helpers

- `scripts/verify/cad_verify.py` — executable stdlib-only CLI supporting `--help`, `--json`, `--dry-run`, `doctor`, `drive`, `feature-map --check`, and `cleanup`.
- `formal/run.sh` — runs exhaustive formal verification (`formal/check.py` + TLC when `java` is present).
- `PYTHON_BIN=python3.13 bash scripts/test/test-global.sh` — runs global repo policy and contract tests.
