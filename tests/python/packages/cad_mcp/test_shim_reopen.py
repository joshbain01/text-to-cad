"""When the server's session ends under several requests at once, each finds a 404 and asks for a new one
(``shim.Proxy._reopen``). Exactly one session is opened for all of them: the rest wait for it and use it,
and none opens a second session that would be left open on the server."""

from __future__ import annotations

import json
import threading
import unittest

from cad_mcp import shim
from cad_mcp.protocol import RequestContext

REQUESTS = 6


class Endpoint:
    """A server whose session ``s1`` has ended: every request on it is answered 404 once all ``REQUESTS`` have
    arrived, so they all find it ended together. Each initialize opens the next session, slowly enough that a
    second one would overlap the first."""

    def __init__(self) -> None:
        self.opened = []
        self.lock = threading.Lock()
        self.together = threading.Barrier(REQUESTS)

    def __call__(self, method, path, body=b"", headers=None, timeout=None):
        message = json.loads(body)
        if message["method"] == "initialize":
            with self.lock:
                session = f"s{len(self.opened) + 2}"
                self.opened.append(session)
            threading.Event().wait(0.05)
            result = {"protocolVersion": "2025-06-18", "serverInfo": {"name": "cad", "version": "0.0.0"}}
            return 200, {"Mcp-Session-Id": session}, json.dumps(
                {"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
        if "id" not in message:
            return 202, {}, b""
        if (headers or {}).get("Mcp-Session-Id") == "s1":
            self.together.wait(timeout=5)
            return 404, {}, b""
        result = {"content": [{"type": "text", "text": "ok"}]}
        return 200, {}, json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()


class ReopenTest(unittest.TestCase):
    def test_requests_that_find_the_session_ended_together_open_one_new_session(self) -> None:
        endpoint = Endpoint()
        proxy = shim.Proxy(call=endpoint)
        proxy.initialize = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test"}}
        proxy.initialized = True
        proxy.session, proxy.protocol = "s1", "2025-06-18"
        answers, errors = [], []

        def request(number):
            try:
                answers.append(proxy.handle("tools/call", {"name": "cad_view", "arguments": {}},
                                            RequestContext(number, {})))
            except BaseException as error:  # noqa: BLE001 - reported below, in the test's own thread
                errors.append(error)

        threads = [threading.Thread(target=request, args=(n,)) for n in range(REQUESTS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive(), "a request never came back")
        self.assertEqual(errors, [])
        self.assertEqual(len(answers), REQUESTS)
        self.assertEqual(endpoint.opened, ["s2"], "one new session for every request that found s1 ended")
        self.assertEqual(proxy.session, "s2")


if __name__ == "__main__":
    unittest.main()
