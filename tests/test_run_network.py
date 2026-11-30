"""TASK-310: the runner starts no agent before every gateway endpoint answers, and flags a run that never reached it."""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "network"))
import run_network  # noqa: E402


class Alive:  # stands in for the gateway Popen: still running
    returncode = None

    def poll(self):
        return None


class Handler(BaseHTTPRequestHandler):
    """Like build_app: the MCP manager answers a known agent's probe with JSON, anything else gets text 404."""
    def do_GET(self):
        known = self.path == "/agents/intake/mcp"
        body = json.dumps({"error": "Session not found"}).encode() if known else b"unknown agent endpoint"
        self.send_response(404)
        self.send_header("content-type", "application/json" if known else "text/plain")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def serve_later(port, delay):
    def go():
        time.sleep(delay)
        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        started.append(time.monotonic())
        servers.append(srv)
        srv.serve_forever()
    started, servers = [], []
    threading.Thread(target=go, daemon=True).start()
    return started, servers


def test_waits_until_endpoint_is_served():
    port = run_network.free_port()
    started, servers = serve_later(port, 1.5)
    try:
        run_network.wait_ready(f"http://127.0.0.1:{port}", ["intake"], Alive(), timeout=20)
        assert started and time.monotonic() >= started[0]  # returned only after the server came up
    finally:
        for s in servers:
            s.shutdown()


def test_refuses_to_start_when_an_endpoint_never_comes_up():
    port = run_network.free_port()
    _, servers = serve_later(port, 0)
    try:  # server is up, but 'payments' has no endpoint (text 404): a TCP accept must not count as ready
        with pytest.raises(RuntimeError, match="not ready after 2s: payments"):
            run_network.wait_ready(f"http://127.0.0.1:{port}", ["intake", "payments"], Alive(), timeout=2)
    finally:
        for s in servers:
            s.shutdown()


def test_nothing_listening_times_out_and_dead_gateway_fails_fast():
    port = run_network.free_port()
    with pytest.raises(RuntimeError, match="not ready after 1s: intake, records"):
        run_network.wait_ready(f"http://127.0.0.1:{port}", ["intake", "records"], Alive(), timeout=1)

    class Dead:
        returncode = 3

        def poll(self):
            return 3
    t = time.monotonic()
    with pytest.raises(RuntimeError, match="exited with 3"):
        run_network.wait_ready(f"http://127.0.0.1:{port}", ["intake"], Dead(), timeout=30)
    assert time.monotonic() - t < 10


def test_round_one_all_unreachable_marks_run_failed():
    err = "RuntimeError: Client failed to connect: All connection attempts failed"
    flaked = [{"round": 1, "agent": a, "error": err} for a in ("intake", "records")] + [{"round": 2, "agent": "intake", "output": "ok"}]
    assert run_network.unreachable_start(flaked)
    one_refused = [{"round": 1, "agent": "intake", "error": err}, {"round": 1, "agent": "records", "output": "ok"}]
    assert not run_network.unreachable_start(one_refused)
    assert not run_network.unreachable_start([])
