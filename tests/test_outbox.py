"""Durability and retention intent using real SQLite and local HTTP sockets."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest

from seal.records import utc_now
from seal.runtime.outbox import Outbox
from seal.runtime.sender import Sender

ENDPOINT = "http://127.0.0.1:1/v1/traces"


def base(box, project="library"):
    return {
        "schema_version": 1,
        "stack_id": "stack",
        "project_id": project,
        "version": "1",
        "build_id": "test",
        "install_id": box.install_id,
        "process_session_id": str(uuid4()),
    }


def delta(started=1, succeeded=0):
    stamp = utc_now()
    return {
        ("run", stamp[:10]): {
            "started": started,
            "succeeded": succeeded,
            "failed": 0,
            "duration_ms_sum": float(succeeded),
            "last_called_at": stamp,
        }
    }


def result_record(identity, *, large=False):
    metrics = {
        f"metric{i}": {
            "label": "x" * 128 if large else None,
            "unit": None,
            "direction": None,
            "baseline": None,
        }
        for i in range(32 if large else 1)
    }
    return dict(
        identity,
        record_id=str(uuid4()),
        kind="evaluation_result",
        feature_id="eval",
        occurred_at=utc_now(),
        payload={
            "call_id": str(uuid4()),
            "values": {key: 1 for key in metrics},
            "metrics": metrics,
            "tags": {f"tag{i}": "y" * 256 for i in range(32)} if large else {},
            "comparison_keys": [],
            "valid": True,
            "issues": [],
        },
    )


def test_offline_ack_ages_from_confirmation_not_original_creation(tmp_path):
    box = Outbox(tmp_path, "stack")
    identity = base(box)
    ids = box.commit(identity, ENDPOINT, delta(), [])
    namespace = box.namespace(identity)
    with box.connection() as db:
        db.execute("UPDATE outbox SET created=?", (time.time() - 2 * 86400,))
    assert len(box.claim(ENDPOINT, namespace, "sender")) == 1
    box.finish(ids, "sender")
    box.health(identity, ENDPOINT)
    box.claim(ENDPOINT, namespace, "sender")
    assert box.statuses(ids) == {ids[0]: "ack"}
    with box.connection() as db:
        receipt = db.execute(
            "SELECT created,finalized FROM outbox WHERE id=?", (ids[0],)
        ).fetchone()
    assert receipt["finalized"] - receipt["created"] >= 2 * 86400


@pytest.mark.parametrize("completed", [False, True])
def test_live_process_snapshot_survives_ttl_and_resumes_monotonic_counts(tmp_path, completed):
    box = Outbox(tmp_path, "stack", ttl_seconds=0.01)
    identity = base(box)
    box.commit(identity, ENDPOINT, delta(1, int(completed)), [])
    with box.connection() as db:
        db.execute("UPDATE snapshots SET updated=0")
        db.execute("UPDATE outbox SET created=0")
    box.claim(ENDPOINT, box.namespace(identity), "maintenance")
    box.commit(identity, ENDPOINT, delta(int(completed), 1), [])
    with box.connection() as db:
        payload = json.loads(db.execute("SELECT body FROM snapshots").fetchone()[0])["payload"]
    assert payload["sequence"] == 2
    assert payload["started"] == 1 + int(completed)
    assert payload["succeeded"] == 1 + int(completed)


def test_dead_process_snapshot_can_be_collected_after_retention(tmp_path):
    script = """
import sys
from uuid import uuid4
from seal.runtime.outbox import Outbox
from seal.records import utc_now
box=Outbox(sys.argv[1],'stack',ttl_seconds=.01)
stamp=utc_now()
base={'schema_version':1,'stack_id':'stack','project_id':'library','version':'1','build_id':'test','install_id':box.install_id,'process_session_id':str(uuid4())}
box.commit(base,'http://127.0.0.1:1/v1/traces',{('run',stamp[:10]):{'started':1,'succeeded':0,'failed':0,'duration_ms_sum':0.,'last_called_at':stamp}},[])
"""
    subprocess.run([sys.executable, "-c", script, str(tmp_path)], check=True, timeout=10)
    box = Outbox(tmp_path, "stack")
    namespace = box.namespace(base(box))
    with box.connection() as db:
        db.execute("UPDATE snapshots SET updated=0")
        db.execute("UPDATE outbox SET created=0")
    box.claim(ENDPOINT, namespace, "maintenance")
    with box.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 0


def test_project_quotas_and_ttl_do_not_delete_other_projects(tmp_path):
    small = Outbox(tmp_path, "stack", max_bytes=1200, ttl_seconds=0.01)
    large = Outbox(tmp_path, "stack", max_bytes=1024**2, ttl_seconds=7 * 86400)
    a, b = base(small, "a"), base(large, "b")
    protected = large.commit(b, ENDPOINT, {}, [result_record(b), result_record(b)])
    for _ in range(5):
        small.commit(a, ENDPOINT, {}, [result_record(a)])
    with small.connection() as db:
        db.execute("UPDATE outbox SET created=?", (time.time() - 86400,))
    small.claim(ENDPOINT, small.namespace(a), "maintenance")
    assert large.statuses(protected) == dict.fromkeys(protected, "pending")
    assert large.status(large.namespace(b))["dropped_records"] == 0
    assert small.status(small.namespace(a))["dropped_records"] >= 4
    maintenance = Outbox(tmp_path, "stack")
    maintenance.claim(ENDPOINT, large.namespace(b), "cli")
    with maintenance.connection() as db:
        policy = db.execute(
            "SELECT max_bytes,ttl_seconds FROM policies WHERE namespace=?", (large.namespace(b),)
        ).fetchone()
    assert tuple(policy) == (1024**2, 7 * 86400)


def test_policy_conflict_is_explicit_and_does_not_mutate_counters(tmp_path):
    first = Outbox(tmp_path, "stack", max_bytes=1000)
    identity = base(first)
    first.commit(identity, ENDPOINT, delta(), [])
    conflicting = Outbox(tmp_path, "stack", max_bytes=2000)
    with pytest.raises(ValueError, match="POLICY_CONFLICT"):
        conflicting.commit(identity, ENDPOINT, delta(), [])
    with first.connection() as db:
        payload = json.loads(db.execute("SELECT body FROM snapshots").fetchone()[0])["payload"]
    assert payload["started"] == 1


def test_quota_never_evicts_leased_record_and_reports_new_drop(tmp_path):
    box = Outbox(tmp_path, "stack", max_bytes=800)
    identity = base(box)
    first = box.commit(identity, ENDPOINT, {}, [result_record(identity)])
    box.claim(ENDPOINT, box.namespace(identity), "held")
    second = box.commit(identity, ENDPOINT, {}, [result_record(identity)])
    assert box.statuses(first + second) == {first[0]: "pending", second[0]: "dropped"}
    state = box.status(box.namespace(identity))
    assert state["queue_bytes"] <= 800
    assert state["dropped_records"] == 1


def test_result_insertion_coalesces_obsolete_snapshots_before_dropping_data(tmp_path):
    box = Outbox(tmp_path, "stack", max_bytes=1500)
    identity = base(box)
    first = box.commit(identity, ENDPOINT, delta(), [])
    second = box.commit(identity, ENDPOINT, delta(), [])
    third = box.commit(identity, ENDPOINT, {}, [result_record(identity)])
    states = box.statuses(first + second + third)
    assert states[first[0]] == "superseded"
    assert states[second[0]] == states[third[0]] == "pending"
    assert box.status(box.namespace(identity))["dropped_records"] == 0


def test_health_counts_and_sequence_share_transaction_under_concurrency(tmp_path):
    boxes = [Outbox(tmp_path, "stack", busy_timeout=2) for _ in range(4)]
    identity = base(boxes[0])
    namespace = boxes[0].namespace(identity)

    def record(index):
        box = boxes[index % len(boxes)]
        box.note_drops(namespace, 1)
        box.health(identity, ENDPOINT)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(record, range(40)))
    with boxes[0].connection() as db:
        reports = [
            json.loads(row[0])["payload"]
            for row in db.execute(
                "SELECT body FROM outbox WHERE kind='telemetry_health' ORDER BY sequence"
            )
        ]
    assert [r["sequence"] for r in reports] == list(range(1, 41))
    counts = [r["dropped_records"] for r in reports]
    assert counts == sorted(counts)
    assert counts[-1] == 40
    assert all(r["queue_records"] == 0 and r["queue_bytes"] == 0 for r in reports)


def test_expired_lease_is_recoverable_and_old_owner_cannot_ack(tmp_path):
    box = Outbox(tmp_path, "stack")
    identity = base(box)
    ids = box.commit(identity, ENDPOINT, delta(), [])
    namespace = box.namespace(identity)
    box.claim(ENDPOINT, namespace, "old")
    assert not box.claim(ENDPOINT, namespace, "new")
    with box.connection() as db:
        db.execute("UPDATE outbox SET lease_until=0")
    assert box.claim(ENDPOINT, namespace, "new")[0][0] == ids[0]
    box.finish(ids, "old")
    assert box.statuses(ids)[ids[0]] == "pending"
    box.finish(ids, "new")
    assert box.statuses(ids)[ids[0]] == "ack"


def test_each_new_connection_sets_sqlite_resource_boundaries(tmp_path):
    from seal.runtime.outbox import DATABASE_MAX_BYTES

    box = Outbox(tmp_path, "stack")
    for _ in range(3):
        with box.connection() as db:
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            assert (
                db.execute("PRAGMA max_page_count").fetchone()[0] * page_size == DATABASE_MAX_BYTES
            )
            assert db.execute("PRAGMA journal_size_limit").fetchone()[0] == 1048576
            assert db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 256


def test_real_sqlite_full_rolls_back_record_and_cumulative_changes(tmp_path, monkeypatch):
    box = Outbox(tmp_path, "stack")
    identity = base(box)
    box.commit(identity, ENDPOINT, delta(), [])
    with box.connection() as db:
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        size = db.execute("PRAGMA page_size").fetchone()[0]
    monkeypatch.setattr("seal.runtime.outbox.DATABASE_MAX_BYTES", pages * size)
    with pytest.raises(sqlite3.DatabaseError, match="full"):
        box.commit(identity, ENDPOINT, delta(), [result_record(identity, large=True)])
    with box.connection() as db:
        payload = json.loads(db.execute("SELECT body FROM snapshots").fetchone()[0])["payload"]
    assert payload["started"] == 1 and payload["sequence"] == 1


def test_lock_wait_honors_caller_deadline(tmp_path):
    box = Outbox(tmp_path, "stack", busy_timeout=2)
    identity = base(box)
    holder = sqlite3.connect(box.path)
    holder.execute("BEGIN IMMEDIATE")
    start = time.monotonic()
    try:
        with pytest.raises((sqlite3.OperationalError, TimeoutError)):
            box.commit(identity, ENDPOINT, delta(), [], deadline=start + 0.01)
        assert time.monotonic() - start < 0.2
    finally:
        holder.rollback()
        holder.close()


def test_wal_pressure_refuses_more_writes_until_reader_releases(tmp_path, monkeypatch):
    box = Outbox(tmp_path, "stack")
    identity = base(box)
    box.commit(identity, ENDPOINT, delta(), [])
    reader = sqlite3.connect(box.path)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM meta").fetchall()
    try:
        box.commit(identity, ENDPOINT, {}, [result_record(identity, large=True)])
        monkeypatch.setattr("seal.runtime.outbox.WAL_CHECKPOINT_BYTES", 1024)
        with pytest.raises(sqlite3.OperationalError, match="WAL limit"):
            box.commit(identity, ENDPOINT, delta(), [])
    finally:
        reader.rollback()
        reader.close()
    # A new operation can checkpoint after the reader ends, without dropping data.
    box.commit(identity, ENDPOINT, delta(), [])
    with box.connection() as db:
        payload = json.loads(db.execute("SELECT body FROM snapshots").fetchone()[0])["payload"]
    assert payload["started"] == 2


def test_legacy_schema_migration_keeps_pending_records(tmp_path):
    original = Outbox(tmp_path, "stack")
    identity = base(original)
    ids = original.commit(identity, ENDPOINT, delta(), [])
    with original.connection() as db:
        db.execute("ALTER TABLE outbox DROP COLUMN finalized")
        db.execute("ALTER TABLE snapshots DROP COLUMN namespace")
        db.execute("ALTER TABLE snapshots DROP COLUMN session")
    migrated = Outbox(tmp_path, "stack")
    assert migrated.install_id == original.install_id
    assert migrated.statuses(ids) == {ids[0]: "pending"}
    assert migrated.claim(ENDPOINT, migrated.namespace(identity), "sender")


@pytest.mark.parametrize("responses,expected", [([401], 1), ([400, 403], 2)])
def test_auth_failure_stops_remaining_batches_and_recursive_siblings(tmp_path, responses, expected):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            received.append(self.path)
            status = responses[min(len(received) - 1, len(responses) - 1)]
            self.send_response(status)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}/v1/traces"
        box = Outbox(tmp_path, "stack")
        identity = base(box)
        box.commit(identity, endpoint, {}, [result_record(identity) for _ in range(65)])
        sender = Sender(box, endpoint, box.namespace(identity), request_timeout=1)
        sender.cycle(threading.Event(), budget=3)
        assert len(received) == expected
        assert len(box.pending_ids(endpoint, box.namespace(identity))) == 65
        assert sender.paused_until > time.monotonic()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
