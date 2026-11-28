"""Recovery and lifecycle contracts, including real HTTP and fresh interpreter exits."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import requests

from seal import Client


def test_host_logging_failure_does_not_replace_business_result(tmp_path, live_server, monkeypatch):
    client = client_for(tmp_path, live_server)
    output = {"score": float("nan")}

    def broken_handler(*args, **kwargs):
        raise OSError("host logging sink unavailable")

    monkeypatch.setattr("seal.runtime.client._LOG.warning", broken_handler)
    try:
        assert client.track("invalid-result", results=("score",))(lambda: output)() is output
        assert client.flush(5)
        assert client.status()["diagnostics"]["INVALID_RESULT"] == 1
    finally:
        client.close()


def client_for(path, url, **options):
    return Client(
        project="lifecycle",
        stack=options.pop("stack", str(uuid4())),
        version="1",
        build_id="test",
        endpoint=url + "/v1/traces",
        state_dir=path,
        checkpoint_interval=0.1,
        send_interval=0.1,
        request_timeout=0.3,
        **options,
    )


def reports(url, client):
    reply = requests.get(url + "/api/v1/results", params={"stack": client.stack}, timeout=3)
    reply.raise_for_status()
    return reply.json()["items"]


def test_locked_results_are_retained_then_confirmed(tmp_path, live_server):
    client = client_for(tmp_path, live_server)
    fn = client.track("measure", results=("score",))(lambda score: {"score": score})
    try:
        fn(1)
        assert client.flush(5)
        db = sqlite3.connect(next(tmp_path.glob("*/telemetry.sqlite3")))
        db.execute("BEGIN IMMEDIATE")
        fn(2)
        fn(3)
        assert client.status()["pending_memory_bytes"] > 0
        start = time.monotonic()
        assert not client.flush(0.02)
        assert time.monotonic() - start < 0.15
        db.rollback()
        db.close()
        assert client.flush(5), client.status()
        assert sorted(
            item["payload"]["values"]["score"] for item in reports(live_server, client)
        ) == [1, 2, 3]
        assert client.status()["pending_memory_bytes"] == 0
    finally:
        client.close()


def test_state_initialization_failure_preserves_counts_and_results(tmp_path, live_server):
    state = tmp_path / "state"
    state.write_text("temporarily blocks directory")
    client = client_for(state, live_server)
    fn = client.track("measure", results=("score",))(lambda: {"score": 1})
    try:
        fn()
        fn()
        assert not client.flush(0.05)
        state.unlink()
        assert client.flush(5), client.status()
        assert len(reports(live_server, client)) == 2
        summary = requests.get(
            live_server + "/api/v1/usage", params={"stack": client.stack}, timeout=3
        ).json()["summary"]
        assert (summary["calls"], summary["succeeded"]) == (2, 2)
    finally:
        client.close()


def test_flush_close_deadline_covers_contended_lock(tmp_path, live_server):
    client = client_for(tmp_path, live_server)
    client.track("run")(lambda: None)()
    acquired, release = threading.Event(), threading.Event()

    def hold():
        with client._lock:
            acquired.set()
            release.wait(2)

    thread = threading.Thread(target=hold)
    thread.start()
    assert acquired.wait(2)
    try:
        for operation in (client.flush, client.close):
            start = time.monotonic()
            assert not operation(0.02)
            assert time.monotonic() - start < 0.15
    finally:
        release.set()
        thread.join(2)
    assert client.close(2)
    assert client.track("after-close")(lambda: 42)() == 42


def test_flush_owns_only_this_client_records(tmp_path, live_server, monkeypatch):
    blocked = client_for(tmp_path, live_server)
    # Control the other producer's schedule; all accepted data still travels over real HTTP.
    monkeypatch.setattr(blocked, "_start_worker", lambda: None)
    blocked.track("blocked")(lambda: 1)()
    with blocked._lock:
        assert blocked._checkpoint()
    with blocked._box.connection() as db:
        db.execute("UPDATE outbox SET next_attempt=? WHERE status='pending'", (time.time() + 120,))
    healthy = client_for(tmp_path, live_server, stack=blocked.stack)
    try:
        healthy.track("healthy")(lambda: 2)()
        assert healthy.flush(5), healthy.status()
        assert blocked._box.pending_ids(blocked.endpoint, blocked._box.namespace(blocked._base))
    finally:
        blocked.close()
        healthy.close()


def test_later_continuous_calls_do_not_extend_flush(tmp_path, live_server):
    client = client_for(tmp_path, live_server)
    fn = client.track("steady")(lambda: None)
    fn()
    stop = threading.Event()

    def produce():
        while not stop.wait(0.002):
            fn()

    producer = threading.Thread(target=produce)
    producer.start()
    try:
        assert client.flush(5), client.status()
        assert producer.is_alive()
    finally:
        stop.set()
        producer.join(2)
        client.close()


def test_import_only_exit_does_not_start_requests_or_state(tmp_path):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state = tmp_path / "never-created"
    script = "from seal import Client; import sys; client=Client(project='import-only',stack='import-only',version='1',build_id='1',endpoint=sys.argv[1],state_dir=sys.argv[2])"
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                script,
                f"http://127.0.0.1:{server.server_port}/v1/traces",
                str(state),
            ],
            cwd=tmp_path,
            timeout=5,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert not seen
        assert not state.exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_memory_result_limit_is_bounded_and_reported(tmp_path, live_server):
    client = client_for(tmp_path, live_server, max_queue_bytes=2048)
    fn = client.track("measure", results=("score",))(lambda: {"score": 1})
    try:
        fn()
        assert client.flush(5)
        db = sqlite3.connect(next(tmp_path.glob("*/telemetry.sqlite3")))
        db.execute("BEGIN IMMEDIATE")
        for _ in range(8):
            fn()
        assert client.status()["pending_memory_bytes"] <= 2048
        assert client.status()["memory_dropped_records"] > 0
        db.rollback()
        db.close()
        assert not client.flush(2)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if client.status().get("dropped_records", 0) > 0:
                break
            time.sleep(0.05)
        assert client.status()["dropped_records"] > 0
    finally:
        client.close()
