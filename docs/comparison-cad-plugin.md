# Comparison: `text-to-cad` vs `cad-plugin`

Side-by-side comparison of this hardened `text-to-cad` fork against `joshbain01/cad-plugin`
(the SolidCraft/KiCad MCP gateway + deterministic engineering kit repository), documenting what
each codebase does better, every gap closed in this branch, and the deliberate boundaries left
in `cad-plugin`.

## Architecture Comparison Matrix

| Dimension | `text-to-cad` (upstream baseline) | `cad-plugin` (`joshbain01/cad-plugin`) | Status in this fork |
|---|---|---|---|
| **CAD kernel & language** | Python `build123d` / OpenCASCADE 8 with persistent hot-reloading daemon (`packages/cad/src/cad_server/engine/`) | SolidCraft CLI (`solidcraft-cli`) + OpenSCAD/KiCad/ngspice | Kept `text-to-cad` multi-skill + persistent engine scaffolding |
| **Plugin & IDE scaffolding** | Multi-host plugin manifests (`.claude-plugin`, `.codex-plugin`, `.cursor-plugin`, `.grok-plugin`, `gemini-extension.json`), unified React viewer (`apps/web/`), Codex MCP App (`apps/mcp/`) | Claude/Copilot MCP client config pointing at remote gateway | Kept `text-to-cad` scaffolding |
| **Instruction hygiene (`/no-prose`)** | `AGENTS.md` (9,270 B) with no automated budget gate | Compact skill files + `CLAUDE.md` | **Closed (Unit 1):** `scripts/test/audit_prose.py` + `tests/python/global/test_prose_audit.py` enforce `<= 9,200 B` `AGENTS.md`, no wall-of-text skill lines, no fixed-sleep tests |
| **Comment & concurrency hygiene (`/no-comments`, `/correct`)** | Unsynchronized `Proxy._reopen` thundering herd + unsynchronized `Proxy.handle` flags + dead `lock` | Strict lock discipline and formal session invariants | **Closed (Unit 2):** single-flight `self._reopening` event in `packages/cad/src/cad_mcp/shim.py`, locked state flags, `tests/python/global/test_comment_hygiene.py`, `tests/python/global/test_core_invariants.py` |
| **Formal verification + statecharts** | None | 5 TLA+ specs (`formal/Gateway{Sessions,Routing,Tokens,Files,Batches}.tla`) + `gateway-formal` skill | **Closed (Unit 3):** 3 TLA+ specs (`formal/EngineSupervisor.tla`, `formal/McpSessions.tla`, `formal/DesignGate.tla`), stdlib BFS checker (`formal/check.py`), Mermaid/HTML statecharts, replay tests (`tests/python/global/test_formal_replay.py`), `.claude/skills/engine-formal/SKILL.md` |
| **Live composable verification CLI & Feature Map** | Unit/policy suites only; no isolated agent driver skill | `cadgw-verify` + `.claude/skills/verify/SKILL.md` | **Closed (Unit 4):** `scripts/verify/cad_verify.py` (`doctor`, `drive`, `feature-map --check`, `cleanup`, `--json`, `--dry-run`), `.claude/skills/verify/SKILL.md`, 4 Feature Map docs, `tests/python/global/test_verify_cli.py` |
| **Independent STL geometry verifier** | Relies on `build123d` scripts self-reporting dimensions | `verify/meshcheck.py` (independent binary/ASCII STL manifold, volume, bbox, Z-slice Kasa circle-fit hole check) | **Closed (Unit 5):** `tools/engineering-kit/meshcheck.py` (pure stdlib) |
| **Content-hash staleness stamps** | None | `cad-kit/kit/stamps.py` (atomic SHA-256 `.stamps/content.json`, catches mtime-preserving reverts) | **Closed (Unit 5):** `tools/engineering-kit/stamps.py` |
| **Evidenced design decisions ledger** | None | `cad-kit/kit/decisions.py` (every material change must carry reproducible evidence) | **Closed (Unit 5):** `tools/engineering-kit/decisions.py` |
| **DAG release gate + waivers + negative-case proof meta-check** | None | `cad-kit/kit/gatelib.py` (transitive staleness, >=20-char waiver rationale, negative-case proof meta-check) | **Closed (Unit 5):** `tools/engineering-kit/gate.py` |
| **Deterministic `STATE.md` map** | None | `cad-kit/kit/statemap.py` (Mermaid graph, effective-vs-claimed capping, shortest blocking chains, digest check) | **Closed (Unit 5):** `tools/engineering-kit/statemap.py` |
| **PCB-vs-enclosure electromechanical fit check** | None | `kicadgw/fit.py` (shared Z-up frame: holes, walls, corner fillets, screw/standoff keepouts, ports, Z lid height) | **Closed (Unit 5):** `tools/engineering-kit/fitcheck.py` |
| **Authenticated remote MCP + `/files/` download leases + token rotation** | Loopback-only `cad_server` HTTP MCP | `bin/mcp_bridge.py` (Bearer token auth, `/files/` leases) + `bin/rotate-token.sh` (`flock` + `fsync` + `os.replace`) | **Closed (Unit 5):** `tools/remote-mcp/auth_proxy.py` + `tools/remote-mcp/rotate-token.sh` |

## Deliberate Boundaries Not Ported

The following `cad-plugin` components are host- or vendor-specific infrastructure and intentionally stay in `cad-plugin` rather than being duplicated in `text-to-cad`:

1. **Host deployment units** — OptiPlex `systemd` unit files (`cadgw.service`), `tailscale serve` wiring, and `install.sh` host bootstrap scripts belong to the deployment host repo, not the portable CAD plugin repo.
2. **Cloudflare Worker OAuth proxy** — `cf-oauth-proxy/` is specific to exposing a private Tailscale funnel to claude.ai over OAuth2.
3. **External KiCad / ngspice / OpenSCAD binary bridges** — `kicadgw/` and `solidcraft-cli` wrappers require dedicated EDA binaries; `text-to-cad` already ships its own `build123d` engine and keeps `tools/engineering-kit/` 100% Python stdlib so every policy check runs anywhere with zero extra system dependencies.

## Verification

Every gap closed in this fork is covered by deterministic local tests (no GitHub Actions required):

```bash
PYTHON_BIN=python3.13 bash scripts/test/test-global.sh \
  tests/python/global/test_prose_audit.py \
  tests/python/global/test_comment_hygiene.py \
  tests/python/global/test_core_invariants.py \
  tests/python/global/test_formal_replay.py \
  tests/python/global/test_verify_cli.py \
  tests/python/global/test_engineering_kit.py \
  tests/python/global/test_remote_mcp_proxy.py
bash formal/run.sh
python3.13 scripts/verify/cad_verify.py doctor
python3.13 scripts/verify/cad_verify.py feature-map --check
```
