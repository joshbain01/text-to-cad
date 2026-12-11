"""Formal model verification and real-code counterexample replay tests.

1. Runs exhaustive BFS verification on every model in formal/ (EngineSupervisor, McpSessions,
   DesignGate) confirming each broken variant fails its predicted invariant and each fixed
   variant passes across every reachable state with zero deadlocks.
2. Replays the exact shortest bug counterexamples from McpSessions and EngineSupervisor against
   the real `cad_mcp.shim.Proxy` and `cad_server.engine.supervisor.Supervisor` implementations.

Standard library alone.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import unittest

from tests.python.support.paths import REPO_ROOT

CAD_SRC = str(REPO_ROOT / "packages/cad/src")
if CAD_SRC not in sys.path:
    sys.path.insert(0, CAD_SRC)

_SPEC = importlib.util.spec_from_file_location("formal_check", REPO_ROOT / "formal/check.py")
assert _SPEC is not None and _SPEC.loader is not None
formal_check = importlib.util.module_from_spec(_SPEC)
sys.modules["formal_check"] = formal_check
_SPEC.loader.exec_module(formal_check)

from cad_mcp.protocol import RequestContext  # noqa: E402
from cad_mcp.shim import Proxy  # noqa: E402
from cad_server.engine.supervisor import Service, Supervisor, Words  # noqa: E402


class _SpawnFakePopen:
    def __init__(self) -> None:
        self.killed = False
        self.stdin = None

    def poll(self):
        return -9 if self.killed else None

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout=None) -> int:
        self.killed = True
        return -9


class FormalReplayTest(unittest.TestCase):
    def test_all_formal_models_prove_bug_and_verify_fix(self) -> None:
        ok, summary = formal_check.verify_all(write_chart_files=False)
        self.assertTrue(ok, json.dumps(summary, indent=2))
        for entry in summary:
            self.assertTrue(entry["bug_caught"], f"{entry['model']}: broken model failed to trigger {entry['expected_bug_invariant']}")
            self.assertTrue(entry["fixed_clean"], f"{entry['model']}: fixed model had violations or deadlocks")
            tla = REPO_ROOT / "formal" / f"{entry['model']}.tla"
            self.assertTrue(tla.is_file(), f"missing TLA+ spec {tla}")

    def test_replay_mcp_sessions_counterexample_against_real_proxy(self) -> None:
        """Replay McpSessions bug trace: HitStale404(w1) -> HitStale404(w2) -> BeginReopen(w1) -> BeginReopen(w2)."""
        opens = 0
        opens_lock = threading.Lock()
        both_saw_404 = threading.Barrier(2)
        first_opening = threading.Event()
        release_open = threading.Event()

        def fake_call(method, path, body, headers, timeout=None):
            nonlocal opens
            msg = json.loads(body)
            if msg.get("method") == "initialize":
                with opens_lock:
                    opens += 1
                    idx = opens
                first_opening.set()
                release_open.wait(timeout=3.0)
                return (
                    200,
                    {"Mcp-Session-Id": f"s{idx + 1}"},
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": msg.get("id"),
                            "result": {
                                "protocolVersion": "2025-06-18",
                                "capabilities": {},
                                "serverInfo": {"name": "cad", "version": "0.11.25"},
                            },
                        }
                    ).encode(),
                )
            if msg.get("method") == "notifications/initialized":
                return 202, {}, b""
            if headers.get("Mcp-Session-Id") == "s1":
                both_saw_404.wait(timeout=3.0)
                return 404, {}, b'{"error":"expired"}'
            return 200, {}, json.dumps({"jsonrpc": "2.0", "id": msg.get("id"), "result": {"ok": True}}).encode()

        proxy = Proxy(call=fake_call)
        proxy.initialize = {"protocolVersion": "2025-06-18", "clientInfo": {"name": "replay"}}
        proxy.initialized = True
        proxy.session = "s1"
        proxy.protocol = "2025-06-18"

        results: list[dict[str, object]] = []
        t1 = threading.Thread(target=lambda: results.append(proxy.handle("tools/list", {}, RequestContext(1, {}))))
        t2 = threading.Thread(target=lambda: results.append(proxy.handle("tools/list", {}, RequestContext(2, {}))))
        t1.start()
        t2.start()
        self.assertTrue(first_opening.wait(timeout=3.0), "first worker never entered _open")
        release_open.set()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)
        self.assertFalse(t1.is_alive() or t2.is_alive())
        self.assertEqual(len(results), 2)
        self.assertEqual(opens, 1, f"SingleFlightReopen violated in real Proxy: opened {opens} sessions")

    def test_replay_supervisor_spawning_stop_kills_in_flight_child(self) -> None:
        """Replay EngineSupervisor bug trace: StartLaunch(k1) -> StopSupervisor -> FinishLaunch(k1) via real _launch()."""
        from unittest.mock import patch
        from cad_server.engine.supervisor import Process

        svc = Service(
            name="worker",
            command=("{python}", "-m", "fake"),
            environment="kernel",
            env="lease",
            words=Words(unstarted="failed {label}", exited="exited {label} {code}", broken="broken {label} {error}"),
            counted=True,
        )
        sup = Supervisor(cap=2, services=(svc,))
        in_flight = _SpawnFakePopen()
        stop_called = threading.Event()

        def fake_start(service, key, label, environment, cwd, **kwargs):
            spawned_cb = kwargs["spawned"]
            # Simulate Supervisor.stop() completing BEFORE Process.start calls spawned(popen)
            stop_called.wait(timeout=3.0)
            spawned_cb(in_flight)
            return None

        with patch.object(Process, "start", side_effect=fake_start):
            t = threading.Thread(target=lambda: sup._launch(svc, "k1", "k1", {}, None, False))
            t.start()
            sup.stop()
            stop_called.set()
            t.join(timeout=3.0)
        self.assertFalse(t.is_alive())
        self.assertTrue(sup.stopped)
        self.assertTrue(in_flight.killed, "NoOrphanAfterStop violated: _launch().spawned() did not kill post-stop child")
        self.assertEqual(in_flight.poll(), -9)


if __name__ == "__main__":
    unittest.main()
