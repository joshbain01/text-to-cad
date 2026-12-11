"""Tests for tools/remote-mcp/auth_proxy.py and rotate-token.sh."""

from __future__ import annotations

import http.client
import http.server
import importlib.util
import json
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from tests.python.support.paths import REPO_ROOT

PROXY_PATH = REPO_ROOT / "tools" / "remote-mcp" / "auth_proxy.py"
ROTATE_PATH = REPO_ROOT / "tools" / "remote-mcp" / "rotate-token.sh"


def _load_proxy():
    name = "cad_remote_auth_proxy"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, PROXY_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class _EchoUpstreamHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        return

    def _echo(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8") if length else ""
        payload = json.dumps(
            {
                "method": self.command,
                "path": self.path,
                "session": self.headers.get("Mcp-Session-Id"),
                "upstream_auth": self.headers.get("Authorization"),
                "body": body,
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Mcp-Session-Id", self.headers.get("Mcp-Session-Id") or "sess-new")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:
        self._echo()

    def do_DELETE(self) -> None:
        self._echo()


class RemoteMcpProxyTests(unittest.TestCase):
    def test_auth_proxy_enforces_bearer_token_forwards_sessions_and_guards_files(self) -> None:
        mod = _load_proxy()
        upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _EchoUpstreamHandler)
        up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        up_thread.start()

        with tempfile.TemporaryDirectory() as tmp:
            files_root = Path(tmp) / "exports"
            files_root.mkdir()
            (files_root / "plate.stl").write_bytes(b"solid-bytes")
            secret = Path(tmp) / "secret.txt"
            secret.write_text("do-not-leak", encoding="utf-8")

            state = mod.ProxyState(
                token="gateway-secret-token",
                upstream_url=f"http://127.0.0.1:{upstream.server_address[1]}",
                upstream_token="upstream-loopback-token",
                files_root=files_root,
            )
            proxy = mod.start_server("127.0.0.1", 0, state)
            px_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
            px_thread.start()
            port = proxy.server_address[1]
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                # 1. Missing and wrong tokens rejected with 401 (server closes unauthenticated conn cleanly)
                conn.request("POST", "/mcp", body=b"{}")
                r0 = conn.getresponse()
                self.assertEqual(r0.status, 401)
                self.assertEqual(r0.getheader("Connection"), "close")
                r0.read()
                conn.close()

                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("POST", "/mcp", body=b"{}", headers={"Authorization": "Bearer wrong"})
                r1 = conn.getresponse()
                self.assertEqual(r1.status, 401)
                r1.read()
                conn.close()

                # 2. Valid token forwards POST /mcp with session & upstream auth
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(
                    "POST",
                    "/mcp",
                    body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
                    headers={
                        "Authorization": "Bearer gateway-secret-token",
                        "Mcp-Session-Id": "sess-42",
                        "Content-Type": "application/json",
                    },
                )
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.getheader("Mcp-Session-Id"), "sess-42")
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["session"], "sess-42")
                self.assertEqual(data["upstream_auth"], "Bearer upstream-loopback-token")

                # 3. Valid /files/ download succeeds; traversal outside files_root returns 404
                conn.request("GET", "/files/plate.stl", headers={"Authorization": "Bearer gateway-secret-token"})
                fresp = conn.getresponse()
                self.assertEqual(fresp.status, 200)
                self.assertEqual(fresp.read(), b"solid-bytes")

                conn.request("GET", "/files/..%2Fsecret.txt", headers={"Authorization": "Bearer gateway-secret-token"})
                tresp = conn.getresponse()
                self.assertEqual(tresp.status, 404)
                tresp.read()

                # 4. Health check works without auth
                conn.request("GET", "/healthz")
                hresp = conn.getresponse()
                self.assertEqual(hresp.status, 200)
                self.assertTrue(json.loads(hresp.read().decode("utf-8"))["ok"])
                conn.close()

                # 5. Non-ASCII auth returns 401 (no TypeError); chunked returns 501; oversized returns 413
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("POST", "/mcp", body=b"{}", headers={"Authorization": "Bearer \xe9"})
                na_resp = conn.getresponse()
                self.assertEqual(na_resp.status, 401)
                na_resp.read()
                conn.close()

                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(
                    "POST",
                    "/mcp",
                    body=b"0\r\n\r\n",
                    headers={"Authorization": "Bearer gateway-secret-token", "Transfer-Encoding": "chunked"},
                )
                ch_resp = conn.getresponse()
                self.assertEqual(ch_resp.status, 501)
                ch_resp.read()
                conn.close()

                state.max_body_bytes = 8
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(
                    "POST",
                    "/mcp",
                    body=b"0123456789",
                    headers={"Authorization": "Bearer gateway-secret-token"},
                )
                big_resp = conn.getresponse()
                self.assertEqual(big_resp.status, 413)
                big_resp.read()
                conn.close()

                # 6. Dead upstream returns 502 instead of raw handler crash
                state.max_body_bytes = 64 * 1024
                upstream.shutdown()
                upstream.server_close()
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(
                    "POST",
                    "/mcp",
                    body=b"{}",
                    headers={"Authorization": "Bearer gateway-secret-token"},
                )
                bad_gw = conn.getresponse()
                self.assertEqual(bad_gw.status, 502)
                bad_gw.read()
                self.assertTrue(state.drain_reads(timeout=1.0))
            finally:
                conn.close()
                proxy.shutdown()
                proxy.server_close()
                upstream.shutdown()
                upstream.server_close()

    def test_rotate_token_atomically_replaces_token_and_preserves_0600_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.env"
            cfg.write_text("OTHER=keep\nexport CAD_GATEWAY_TOKEN=old-token\n", encoding="utf-8")
            cfg.chmod(0o600)
            proc = subprocess.run(
                ["bash", str(ROTATE_PATH), str(cfg), "sleep 0.2 &"],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
                env={"PATH": "/usr/bin:/bin", "PYTHON_BIN": sys.executable},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            new_token = proc.stdout.strip().splitlines()[0]
            self.assertGreater(len(new_token), 40)
            self.assertNotEqual(new_token, "old-token")
            text = cfg.read_text(encoding="utf-8")
            self.assertIn("OTHER=keep\n", text)
            self.assertIn(f"export CAD_GATEWAY_TOKEN={new_token}\n", text)
            self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o600)

            # Second immediate rotation must not block on the backgrounded restart child (fd 9 released)
            proc2 = subprocess.run(
                ["bash", str(ROTATE_PATH), str(cfg)],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
                env={"PATH": "/usr/bin:/bin", "PYTHON_BIN": sys.executable},
            )
            self.assertEqual(proc2.returncode, 0, proc2.stderr)


if __name__ == "__main__":
    unittest.main()
