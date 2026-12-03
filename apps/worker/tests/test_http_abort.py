"""Audit B-2: BYOK/connector HTTP calls stop on cancellation and at the overall
deadline, even when the server keeps the connection busy (slow drip)."""

from __future__ import annotations

import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from worker.engine.call_scope import CallAbortedError, CallScope, run_in_scope
from worker.integrations.config import ConnectionConfig
from worker.integrations.errors import IntegrationTimeoutError
from worker.integrations.http import HttpClient
from worker.integrations.netpolicy import DestinationPolicy


class Drip(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "1000")
        self.end_headers()
        try:
            for _ in range(200):  # one byte every 0.1 s: each read is "fast"
                self.wfile.write(b" ")
                self.wfile.flush()
                time.sleep(0.1)
        except OSError:
            pass

    def log_message(self, *_a) -> None:
        pass


@pytest.fixture
def drip_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Drip)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _client(url: str, timeout_ms: int) -> HttpClient:
    conn = ConnectionConfig(name="drip", connector="drip@1", base_url=url, timeout_ms=timeout_ms,
                            connect_timeout_ms=2000)
    return HttpClient(conn, None, policy=DestinationPolicy())


def test_overall_deadline_beats_a_slow_drip(drip_url):
    start = time.monotonic()
    with pytest.raises(IntegrationTimeoutError):
        _client(drip_url, 1500).request("POST", "/x", body={})
    assert time.monotonic() - start < 4  # per-read timeouts alone would run ~20 s


def test_cancellation_closes_the_connection(drip_url):
    scope = CallScope()
    threading.Timer(0.5, scope.abort, args=("user cancelled",)).start()
    start = time.monotonic()
    with pytest.raises(CallAbortedError):
        run_in_scope(scope, lambda: _client(drip_url, 30_000).request("POST", "/x", body={}))
    assert time.monotonic() - start < 3
