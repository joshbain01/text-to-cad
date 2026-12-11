# Feature Map

Maintained inventory of user-facing surfaces in `text-to-cad`. A verification pass that checks only one convenient entry point is incomplete when other features in this map are affected by the change.

| Feature | Surface | Spec |
| --- | --- | --- |
| CLI & Help Surface | `cad` / `cad_verify.py` CLI commands, flags, exit codes | [cli-surface.md](cli-surface.md) |
| Streamable HTTP MCP Sessions | `POST/DELETE /mcp`, session isolation, single-flight reopen | [mcp-http-sessions.md](mcp-http-sessions.md) |
| Engine Supervisor & Workers | `cad_server.engine.supervisor`, worker cap, clean shutdown | [engine-supervisor.md](engine-supervisor.md) |
| Formal Models & Repo Policy Gates | `formal/run.sh`, `audit_prose.py`, comment hygiene, CI selection | [formal-and-policy.md](formal-and-policy.md) |

Check map integrity (index links + required H2 headings):

```bash
python3.13 scripts/verify/cad_verify.py feature-map --check --json
```
