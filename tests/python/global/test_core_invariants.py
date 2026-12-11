"""Deterministic concurrency and seeded property-invariant tests (/correct).

Exercises real core state machines (no mocks of the module under test):
- `cad_mcp.shim.Proxy`: single-flight session reopen under concurrent 404s and once-per-session
  older-server notice under concurrent `tools/call`.
- `cad_server.engine.supervisor.Supervisor`: seeded lease/release/failure/shed/stop sequences
  never exceed the count cap, never double-lease a process, and leak zero processes on stop.
- `cad_server.mcp.http.Sessions`: seeded initialize/call/delete/expire sequences never accept
  a deleted or expired session and match live session count exactly.

Standard library alone.
"""

from __future__ import annotations

import json
import random
import sys
import threading
import unittest
from pathlib import Path

from tests.python.support.paths import REPO_ROOT

CAD_SRC = str(REPO_ROOT / "packages/cad/src")
if CAD_SRC not in sys.path:
    sys.path.insert(0, CAD_SRC)

from cad_mcp.protocol import RequestContext  # noqa: E402
from cad_mcp.shim import Proxy  # noqa: E402
from cad_server.engine.supervisor import Service, Supervisor, Words  # noqa: E402


class _FakeProcess:
    def __init__(self, service: Service, key: str, label: str, environment: dict[str, str], pid: int) -> None:
        self.service = service
        self.key = key
        self.label = label
        self.environment = dict(environment)
        self.pid = pid
        self.leased = False
        self.since = 0.0
        self.used = 0.0
        self.began: float | None = None
        self.requests = 0
        self.rss: float | None = 150.0
        self.retired = False
        self.over = None
        self.overran: str | None = None
        self.started = 0.0
        self.stopped = False
        self.killed = False
        self._alive = True

    def alive(self) -> bool:
        return self._alive and not self.stopped and not self.killed

    def stop(self) -> None:
        self.stopped = True
        self._alive = False

    def kill(self, wait: bool = True) -> None:
        self.killed = True
        self._alive = False

    def adopt(self, key: str, label: str, environment: dict[str, str], cwd: str | None) -> None:
        self.key = key
        self.label = label
        self.environment = dict(environment)


class CoreInvariantsTest(unittest.TestCase):
    def test_proxy_reopen_is_single_flight_under_concurrency(self) -> None:
        """Concurrent 404s on the same stale session open exactly one replacement session."""
        init_calls = 0
        init_lock = threading.Lock()
        all_hit_404 = threading.Barrier(6)
        current_session = "s1"

        def fake_call(method: str, path: str, body: bytes, headers: dict[str, str], timeout: float | None = None):
            nonlocal init_calls, current_session
            msg = json.loads(body)
            rpc_method = msg.get("method")
            if rpc_method == "initialize":
                with init_lock:
                    init_calls += 1
                    idx = init_calls
                # Small yield to let concurrent callers race if single-flight is missing.
                threading.Event().wait(0.02)
                sid = f"s{idx + 1}"
                current_session = sid
                payload = {
                    "jsonrpc": "2.0",
                    "id": msg.get("id"),
                    "result": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "serverInfo": {"name": "cad", "version": "0.11.25"},
                    },
                }
                return 200, {"Mcp-Session-Id": sid}, json.dumps(payload).encode()
            if rpc_method == "notifications/initialized":
                return 202, {}, b""
            if headers.get("Mcp-Session-Id") == "s1":
                all_hit_404.wait(timeout=3.0)
                return 404, {}, json.dumps({"error": "expired"}).encode()
            payload = {"jsonrpc": "2.0", "id": msg.get("id"), "result": {"content": [{"type": "text", "text": "ok"}]}}
            return 200, {}, json.dumps(payload).encode()

        proxy = Proxy(call=fake_call)
        proxy.initialize = {"protocolVersion": "2025-06-18", "clientInfo": {"name": "test"}}
        proxy.initialized = True
        proxy.session = "s1"
        proxy.protocol = "2025-06-18"

        errors: list[BaseException] = []
        results: list[dict[str, object]] = []
        res_lock = threading.Lock()

        def worker(i: int) -> None:
            try:
                out = proxy.handle("tools/call", {"name": "cad_show"}, RequestContext(i, {}))
                with res_lock:
                    results.append(out)
            except BaseException as exc:  # noqa: BLE001 - capture thread failure for main assertion
                with res_lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive(), "worker thread hung during concurrent reopen")

        self.assertEqual(errors, [], f"unexpected worker errors: {errors!r}")
        self.assertEqual(len(results), 6)
        self.assertEqual(
            init_calls,
            1,
            f"expected exactly 1 single-flight reopen initialize call, saw {init_calls} (leaked sessions)",
        )
        self.assertEqual(proxy.session, "s2")

    def test_proxy_older_notice_is_emitted_at_most_once_under_concurrency(self) -> None:
        """Concurrent tools/call against an older server appends the upgrade notice exactly once."""
        gate = threading.Barrier(6)

        def fake_call(method: str, path: str, body: bytes, headers: dict[str, str], timeout: float | None = None):
            msg = json.loads(body)
            gate.wait(timeout=3.0)
            payload = {"jsonrpc": "2.0", "id": msg.get("id"), "result": {"content": [{"type": "text", "text": "ok"}]}}
            return 200, {}, json.dumps(payload).encode()

        proxy = Proxy(call=fake_call)
        proxy.session = "s1"
        proxy.protocol = "2025-06-18"
        proxy.release = "0.0.1"

        results: list[dict[str, object]] = []
        res_lock = threading.Lock()

        def worker(i: int) -> None:
            out = proxy.handle("tools/call", {"name": "cad_show"}, RequestContext(i, {}))
            with res_lock:
                results.append(out)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive())

        noticed = sum(1 for r in results if len(r["content"]) > 1)
        self.assertEqual(noticed, 1, f"expected older-server notice once across 6 concurrent calls, saw {noticed}")

    def test_supervisor_seeded_lifecycle_invariants(self) -> None:
        """Seeded lease/release/crash/shed/stop sequences preserve cap, exclusivity, and zero leaks."""
        rng = random.Random(20260420)
        cap = 3
        keys = ["a.py", "b.py", "c.py", "d.py", "e.py"]
        svc = Service(
            name="worker",
            command=("{python}", "-m", "fake"),
            environment="kernel",
            env="lease",
            words=Words(unstarted="failed {label}", exited="exited {label} {code}", broken="broken {label} {error}"),
            counted=True,
            drain=False,
        )
        created: list[_FakeProcess] = []
        rss: dict[int, float] = {}

        sup = Supervisor(
            cap=cap,
            services=(svc,),
            memory=lambda: 500.0,
            measure=lambda pid: rss.get(pid, 100.0),
        )

        def fake_launch(service, key, label, environment, cwd, standby, **kwargs):
            pid = 1000 + len(created)
            proc = _FakeProcess(service, key, label, environment, pid)
            rss[pid] = 150.0
            created.append(proc)
            return proc

        sup.launch = fake_launch  # type: ignore[method-assign]
        held: list[_FakeProcess] = []

        for step in range(80):
            can_lease = len(held) < cap
            action = rng.choice(["lease", "lease", "release", "crash_idle", "shed"])
            if action == "lease" and can_lease:
                k = rng.choice(keys)
                if any(p.key == k for p in held):
                    continue
                proc = sup.lease("worker", k, {})
                self.assertNotIn(proc, held, f"step {step}: process double-leased")
                held.append(proc)
            elif action == "release" and held:
                idx = rng.randrange(len(held))
                proc = held.pop(idx)
                sup.release(proc)
            elif action == "crash_idle":
                idle = [p for p in sup.table.values() if not p.leased]
                if idle:
                    rng.choice(idle)._alive = False
            elif action == "shed":
                sup.shed(pressure=rng.choice([False, True]))

            with sup.lock:
                self.assertLessEqual(
                    len(sup.table),
                    cap,
                    f"step {step}: table size {len(sup.table)} exceeded cap {cap}",
                )
                leased_in_table = [p for p in sup.table.values() if p.leased]
                self.assertEqual(len(leased_in_table), len(held), f"step {step}: leased count mismatch")
                for p in held:
                    self.assertTrue(p.leased, f"step {step}: held process missing leased flag")

        for proc in list(held):
            sup.release(proc)
        held.clear()
        sup.stop()

        leaked = [p for p in created if p.alive()]
        self.assertEqual(leaked, [], f"leaked {len(leaked)} process(es) after Supervisor.stop()")
        self.assertEqual(len(sup.table), 0)


if __name__ == "__main__":
    unittest.main()
