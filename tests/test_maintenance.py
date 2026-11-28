"""Public CLI deadline and recovery checks with real SQLite and HTTP sockets."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest

from seal.records import utc_now
from seal.runtime.maintenance import discover, flush_pending
from seal.runtime.outbox import Outbox
from seal.runtime.sender import Sender
from seal.server.app import decode_records
from seal.server.store import Store


@pytest.fixture(autouse=True)
def enabled(monkeypatch):
    monkeypatch.delenv("SEAL_TELEMETRY", raising=False)


def enqueue(root, endpoint, *, stack="stack", project="project"):
    box = Outbox(root, stack)
    identity = {
        "schema_version": 1,
        "stack_id": stack,
        "project_id": project,
        "version": "1",
        "build_id": "test",
        "install_id": box.install_id,
        "process_session_id": str(uuid4()),
    }
    stamp = utc_now()
    ids = box.commit(
        identity,
        endpoint,
        {
            ("run", stamp[:10]): {
                "started": 1,
                "succeeded": 1,
                "failed": 0,
                "duration_ms_sum": 1.0,
                "last_called_at": stamp,
            }
        },
        [],
    )
    return box, box.namespace(identity), ids


class Receiver:
    def __init__(self, database):
        self.store = Store(database)
        self.drip = False
        self.pieces = 200
        self.interval = 0.03
        self.committed = threading.Event()
        self.stop = threading.Event()
        self.requests = 0

    def count(self):
        with self.store.connect() as db:
            return db.execute("SELECT COUNT(*) FROM records").fetchone()[0]


@contextmanager
def receiver(database):
    state = Receiver(database)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            state.requests += 1
            records = decode_records(self.rfile.read(int(self.headers["Content-Length"])))
            state.store.ingest(records)
            state.committed.set()
            # Valid unknown protobuf fields sustain traffic below the socket
            # inactivity timeout while exceeding the requested total deadline.
            body = b"\x98\x06\x00" * state.pieces if state.drip else b""
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                for offset in range(0, len(body), 3):
                    self.wfile.write(body[offset : offset + 3])
                    self.wfile.flush()
                    if state.stop.wait(state.interval):
                        break
            except OSError:
                pass  # A deadline-bounded CLI is expected to close its socket.

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}/v1/traces"
    finally:
        state.stop.set()
        server.shutdown()
        server.server_close()
        worker.join(timeout=1)


def cli_flush(root, timeout):
    started = time.monotonic()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "seal",
            "telemetry",
            "flush",
            "--state-dir",
            str(root),
            "--timeout",
            str(timeout),
        ],
        capture_output=True,
        text=True,
        timeout=4,
        check=False,
        env={**os.environ, "SEAL_TELEMETRY": "on"},
    )
    return result, time.monotonic() - started


def test_cli_flush_multiple_stacks_and_projects(tmp_path):
    root = tmp_path / "state"
    with receiver(tmp_path / "receiver.sqlite3") as (state, endpoint):
        queued = [
            enqueue(root, endpoint, stack=f"stack{index % 3}", project=f"project{index}")
            for index in range(12)
        ]
        result, elapsed = cli_flush(root, 2)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {"confirmed": True}
        assert all(box.statuses(ids) == {ids[0]: "ack"} for box, _, ids in queued)
        assert state.count() == 12
        print(f"multi_namespace_cli_seconds={elapsed:.3f} namespaces=12 stacks=3")


def test_cli_deadline_survives_drip_then_durable_lease_recovers(tmp_path):
    root = tmp_path / "state"
    baseline, startup = cli_flush(tmp_path / "empty", 1)
    assert baseline.returncode == 0
    with receiver(tmp_path / "receiver.sqlite3") as (state, endpoint):
        state.drip = True
        box, _, ids = enqueue(root, endpoint)
        result, elapsed = cli_flush(root, 0.4)
        assert result.returncode == 1, result.stderr
        assert json.loads(result.stdout) == {"confirmed": False}
        assert elapsed < startup + 1.2
        assert elapsed < 3
        assert state.committed.wait(0.2)
        assert state.count() == 1
        with box.connection() as db:
            row = db.execute("SELECT * FROM outbox WHERE id=?", (ids[0],)).fetchone()
        assert row["status"] == "pending"
        assert row["lease_owner"] is not None
        assert row["lease_until"] > time.time()
        # No SQL shortcut: a killed command's lease must expire naturally.
        time.sleep(max(0, row["lease_until"] - time.time()) + 0.05)
        state.drip = False
        recovered, recovery_elapsed = cli_flush(root, 2)
        assert recovered.returncode == 0, recovered.stderr
        assert box.statuses(ids) == {ids[0]: "ack"}
        assert state.requests == 2
        assert state.count() == 1  # Reference Store deduplicates the replay.
        print(
            f"drip_cli_seconds={elapsed:.3f} startup_seconds={startup:.3f} "
            f"timeout_seconds=0.4 recovery_cli_seconds={recovery_elapsed:.3f} "
            "natural_lease_expiry=15s receiver_rows=1 deliveries=2"
        )


def test_slow_endpoint_does_not_prevent_other_namespace_ack(tmp_path):
    root = tmp_path / "state"
    with (
        receiver(tmp_path / "slow.sqlite3") as (slow, slow_endpoint),
        receiver(tmp_path / "fast.sqlite3") as (fast, fast_endpoint),
    ):
        slow.drip = True
        slow.pieces = 30
        enqueue(root, slow_endpoint, project="slow")
        box, _, ids = enqueue(root, fast_endpoint, project="fast")
        start = time.monotonic()
        assert flush_pending(root, 0.3) is False
        elapsed = time.monotonic() - start
        assert elapsed < 0.6
        assert fast.count() == 1
        assert box.statuses(ids) == {ids[0]: "ack"}
        print(f"mixed_endpoints_api_seconds={elapsed:.3f} timeout_seconds=0.3 fast_ack=true")


def test_cli_locked_database_respects_deadline_and_recovers(tmp_path):
    root = tmp_path / "state"
    with receiver(tmp_path / "receiver.sqlite3") as (state, endpoint):
        queued = [enqueue(root, endpoint, project=f"p{index}") for index in range(6)]
        box = queued[0][0]
        with sqlite3.connect(box.path) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            result, elapsed = cli_flush(root, 0.03)
            assert result.returncode == 1
            assert elapsed < 1.5
            assert state.count() == 0
            blocker.rollback()
        assert all(box.statuses(ids) == {ids[0]: "pending"} for box, _, ids in queued)
        recovered, _ = cli_flush(root, 2)
        assert recovered.returncode == 0, recovered.stderr
        assert state.count() == 6
        print(f"locked_cli_seconds={elapsed:.3f} timeout_seconds=0.03 recovered_rows=6")


def test_late_valid_ack_does_not_strand_normal_sender_lease(tmp_path):
    with receiver(tmp_path / "receiver.sqlite3") as (state, endpoint):
        state.drip = True
        state.pieces = 6
        state.interval = 0.02
        box, namespace, ids = enqueue(tmp_path / "state", endpoint)
        sender = Sender(box, endpoint, namespace)
        sender.cycle(threading.Event(), budget=0.05)
        assert box.statuses(ids) == {ids[0]: "ack"}
        with box.connection() as db:
            assert db.execute("SELECT lease_owner FROM outbox").fetchone()[0] is None


def test_local_database_gate_wait_obeys_caller_deadline(tmp_path):
    box, namespace, _ = enqueue(tmp_path, "http://127.0.0.1:1/v1/traces")
    entered = threading.Event()
    release = threading.Event()

    def hold_connection():
        with box.connection():
            entered.set()
            release.wait(2)

    holder = threading.Thread(target=hold_connection)
    holder.start()
    try:
        assert entered.wait(1)
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            box.status(namespace, deadline=start + 0.02)
        assert time.monotonic() - start < 0.2
        start = time.monotonic()
        assert flush_pending(tmp_path, 0.03) is False
        assert time.monotonic() - start < 0.2
    finally:
        release.set()
        holder.join(timeout=1)
    assert not holder.is_alive()


def test_discovery_failures_reach_api_and_cli(tmp_path):
    box, _, _ = enqueue(tmp_path, "http://127.0.0.1:1/v1/traces")
    with box.connection() as db:
        db.execute("UPDATE outbox SET namespace='not-json'")
    with pytest.raises(ValueError):
        flush_pending(tmp_path, 1)
    result, _ = cli_flush(tmp_path, 1)
    assert result.returncode == 1
    assert "seal:" in result.stderr
    assert "confirmed" not in result.stdout


def test_discover_reuses_stack_and_keeps_saved_project_policies(tmp_path):
    endpoint = "http://127.0.0.1:1/v1/traces"
    box, _, _ = enqueue(tmp_path, endpoint, project="first")
    enqueue(tmp_path, endpoint, project="second")
    with box.connection() as db:
        db.execute("UPDATE policies SET max_bytes=234567,ttl_seconds=321")
    found = list(discover(tmp_path))
    assert len(found) == 2
    assert found[0][0] is found[1][0]
    with box.connection() as db:
        assert {tuple(row) for row in db.execute("SELECT max_bytes,ttl_seconds FROM policies")} == {
            (234567, 321)
        }


@pytest.mark.parametrize("timeout", [-1, float("inf"), float("nan")])
def test_invalid_timeout_is_rejected(tmp_path, timeout):
    with pytest.raises(ValueError, match="finite and nonnegative"):
        flush_pending(tmp_path, timeout)
