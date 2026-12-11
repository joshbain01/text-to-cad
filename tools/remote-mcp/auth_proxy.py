#!/usr/bin/env python3
"""Authenticated Streamable HTTP MCP reverse proxy + scoped /files/ artifact download leases.

Closes the remote-access gap between local-only cad_server and cad-plugin's gateway:
- Constant-time Bearer token validation (hmac.compare_digest) on every /mcp and /files/ request
- Transparent forwarding of POST/DELETE /mcp (including Mcp-Session-Id & Mcp-Protocol-Version)
  to a loopback cad_server upstream URL (re-attaching upstream token if configured)
- Scoped, traversal-proof /files/<relpath> read-only artifact downloads from an explicit root
  directory with active-reader lease tracking for clean shutdown

Standard library alone.
"""

from __future__ import annotations

import argparse
import hmac
import http.client
import http.server
import json
import os
import threading
from pathlib import Path
from urllib.parse import unquote, urlsplit


class ProxyState:
    def __init__(
        self,
        *,
        token: str,
        upstream_url: str,
        upstream_token: str = "",
        files_root: Path | None = None,
        max_body_bytes: int = 10 * 1024 * 1024,
        upstream_timeout: float = 120.0,
    ) -> None:
        self.token = token
        self.upstream_url = upstream_url.rstrip("/")
        self.upstream_token = upstream_token
        self.files_root = files_root.resolve() if files_root is not None else None
        self.max_body_bytes = max_body_bytes
        self.upstream_timeout = upstream_timeout
        self.lock = threading.Lock()
        self._drained = threading.Condition(self.lock)
        self.active_reads = 0

    def authorized(self, header_value: str | None) -> bool:
        if not header_value or not header_value.startswith("Bearer "):
            return False
        presented = header_value[len("Bearer ") :]
        return bool(self.token) and hmac.compare_digest(
            presented.encode("utf-8", "surrogatepass"),
            self.token.encode("utf-8"),
        )

    def drain_reads(self, timeout: float = 5.0) -> bool:
        with self._drained:
            return self._drained.wait_for(lambda: self.active_reads == 0, timeout=timeout)

    def resolve_file(self, rel: str) -> Path | None:
        if self.files_root is None:
            return None
        cleaned = unquote(rel).lstrip("/")
        if not cleaned or "\x00" in cleaned:
            return None
        candidate = (self.files_root / cleaned).resolve()
        try:
            candidate.relative_to(self.files_root)
        except ValueError:
            return None
        return candidate if candidate.is_file() else None


def make_handler(state: ProxyState) -> type[http.server.BaseHTTPRequestHandler]:
    parsed_upstream = urlsplit(state.upstream_url)

    class AuthProxyHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30

        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, code: int, body: dict[str, object], *, close: bool = False) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if close:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            self.wfile.write(raw)

        def _require_auth(self) -> bool:
            if not state.authorized(self.headers.get("Authorization")):
                self._send_json(401, {"error": "unauthorized"}, close=True)
                return False
            return True

        def _forward_mcp(self) -> None:
            if not self._require_auth():
                return
            if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                self._send_json(501, {"error": "chunked transfer-encoding not supported"}, close=True)
                return
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                length = 0
            else:
                try:
                    length = int(raw_len)
                except ValueError:
                    self._send_json(400, {"error": "invalid Content-Length"}, close=True)
                    return
                if length < 0:
                    self._send_json(400, {"error": "negative Content-Length"}, close=True)
                    return
                if length > state.max_body_bytes:
                    self._send_json(413, {"error": "payload too large"}, close=True)
                    return
            payload = self.rfile.read(length) if length > 0 else b""
            fwd_headers = {
                "Accept": self.headers.get("Accept", "application/json, text/event-stream"),
                "Content-Type": self.headers.get("Content-Type", "application/json"),
            }
            for h in ("Mcp-Session-Id", "Mcp-Protocol-Version"):
                val = self.headers.get(h)
                if val:
                    fwd_headers[h] = val
            if state.upstream_token:
                fwd_headers["Authorization"] = f"Bearer {state.upstream_token}"
            conn = http.client.HTTPConnection(
                parsed_upstream.hostname,
                parsed_upstream.port,
                timeout=state.upstream_timeout,
            )
            try:
                conn.request(self.command, "/mcp", body=payload, headers=fwd_headers)
                resp = conn.getresponse()
                resp_body = resp.read()
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    kl = k.lower()
                    if kl in ("content-type", "mcp-session-id", "mcp-protocol-version", "allow"):
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                self.wfile.write(resp_body)
            except TimeoutError:
                self._send_json(504, {"error": "upstream timeout"}, close=True)
            except (OSError, http.client.HTTPException):
                self._send_json(502, {"error": "upstream unavailable"}, close=True)
            finally:
                conn.close()

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path == "/healthz":
                self._send_json(200, {"ok": True})
                return
            if path.startswith("/files/"):
                if not self._require_auth():
                    return
                target = state.resolve_file(path[len("/files/") :])
                if target is None:
                    self._send_json(404, {"error": "file not found"}, close=True)
                    return
                with state.lock:
                    state.active_reads += 1
                try:
                    data = target.read_bytes()
                finally:
                    with state._drained:
                        state.active_reads -= 1
                        if state.active_reads == 0:
                            state._drained.notify_all()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self._send_json(404, {"error": "not found"}, close=True)

        def do_POST(self) -> None:
            if urlsplit(self.path).path != "/mcp":
                self._send_json(404, {"error": "not found"}, close=True)
                return
            self._forward_mcp()

        def do_DELETE(self) -> None:
            if urlsplit(self.path).path != "/mcp":
                self._send_json(404, {"error": "not found"}, close=True)
                return
            self._forward_mcp()

    return AuthProxyHandler


def start_server(
    host: str,
    port: int,
    state: ProxyState,
) -> http.server.ThreadingHTTPServer:
    return http.server.ThreadingHTTPServer((host, port), make_handler(state))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Authenticated remote MCP reverse proxy + /files/ lease server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--upstream", required=True, help="Loopback cad_server origin URL (e.g. http://127.0.0.1:3245).")
    parser.add_argument("--upstream-token", default=os.environ.get("CAD_UPSTREAM_TOKEN", ""))
    parser.add_argument("--token", default=os.environ.get("CAD_GATEWAY_TOKEN", ""))
    parser.add_argument("--files-root", help="Optional read-only artifact root served under /files/.")
    args = parser.parse_args(argv)
    if not args.token:
        raise SystemExit("CAD_GATEWAY_TOKEN or --token is required")
    state = ProxyState(
        token=args.token,
        upstream_url=args.upstream,
        upstream_token=args.upstream_token,
        files_root=Path(args.files_root) if args.files_root else None,
    )
    server = start_server(args.host, args.port, state)
    print(f"listening on http://{server.server_address[0]}:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        state.drain_reads(timeout=5.0)
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
