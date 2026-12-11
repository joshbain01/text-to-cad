# Streamable HTTP MCP Sessions

## Sub-features

- JSON-RPC 2.0 `initialize` -> `notifications/initialized` -> `tools/list` over `POST /mcp` (`2025-11-25` transport).
- Cross-origin `Origin` header rejection (`403`).
- Explicit session teardown (`DELETE /mcp` -> `200`) and stale session rejection (`404`).
- Stdio `Proxy._reopen` single-flight recovery when concurrent workers hit `404` on an expired session.

## How to get to it (user POV)

An MCP host connects to `cad-mcp` (stdio proxy) or directly to the engine's Streamable HTTP `/mcp` URL returned by `cad.engine.client.request({'op': 'http'})`, sending `Accept: application/json, text/event-stream` and `Content-Type: application/json`.

## Driving it with `cad_verify.py`

```bash
python3.13 scripts/verify/cad_verify.py drive --json
```

Observable end state: `tmp/verify/evidence/<run-id>/evidence.json` records `ok: true` for `mcp_initialize`, `mcp_tools_list`, `mcp_cross_origin_rejected` (`403`), and `mcp_session_delete_and_404` (`200` then `404`), and `tmp/verify/evidence/<run-id>/transcript.log` persists after `cleanup`.

## Gotchas

- A fresh checkout has no built `packages/cad/src/cad_server/_runtime/` directory until `scripts/bundle/bundle.sh` runs; `cad_verify.py drive` supplies minimal temporary `page/{index,shell}.html` scaffolding via `CAD_VIEWER_DIST` and removes it during `cleanup`.
- `cad_server/mcp/host.py` only offers MCP App tools (`cad_open`, `cad_show`, etc.) when `initialize.params.clientInfo.name == "codex-mcp-client"` (all other clients intentionally get an empty `tools/list` unless `CAD_MCP_PRESENTATION` is overridden).
- Omitting either `application/json` or `text/event-stream` from `Accept` returns `406` by design.
