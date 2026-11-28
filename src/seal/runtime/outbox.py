"""Transactional project-scoped queues, durable receipts and process-safe snapshots."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psutil

from seal.records import canonical_json, record_key, utc_now, validate_record

DEFAULT_MAX_BYTES = 50 * 1024**2
DEFAULT_TTL = 7 * 86400
DATABASE_MAX_BYTES = 256 * 1024**2
WAL_CHECKPOINT_BYTES = 16 * 1024**2
MAINTENANCE_ROWS = 128
RECEIPT_SECONDS = 86400
_sqlite_gate = threading.RLock()


def _before_fork():
    _sqlite_gate.acquire()


def _after_fork_parent():
    _sqlite_gate.release()


def _after_fork_child():
    global _sqlite_gate
    _sqlite_gate = threading.RLock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(
        before=_before_fork,
        after_in_parent=_after_fork_parent,
        after_in_child=_after_fork_child,
    )


@contextmanager
def sqlite_guard(*, deadline=None):
    """Fork only after runtime-owned SQLite connections have fully closed.

    The gate covers short database scopes, never network or business locks.
    Deadline callers also bound the time spent waiting for another local thread.
    """
    gate = _sqlite_gate
    timeout = -1 if deadline is None else max(0, deadline - time.monotonic())
    if not gate.acquire(timeout=timeout):
        raise TimeoutError("local state deadline expired waiting for SQLite")
    try:
        _check_deadline(deadline)
        yield
    finally:
        gate.release()


def _check_deadline(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("local state deadline expired")


class Outbox:
    def __init__(
        self,
        root: Path,
        stack: str,
        *,
        max_bytes: int | None = None,
        ttl_seconds: float | None = None,
        busy_timeout: float = 0.05,
        deadline=None,
    ):
        self.directory = Path(root) / hashlib.sha256(stack.encode()).hexdigest()[:24]
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "telemetry.sqlite3"
        self.max_bytes, self.ttl_seconds = max_bytes, ttl_seconds
        self.busy_timeout = busy_timeout
        self._process_identity = None
        with self.connection(deadline=deadline) as db:
            db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS snapshots(
                    key TEXT PRIMARY KEY,body TEXT NOT NULL,updated REAL NOT NULL,
                    namespace TEXT,session TEXT);
                CREATE TABLE IF NOT EXISTS sessions(
                    session TEXT PRIMARY KEY,pid INTEGER NOT NULL,birth REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS policies(
                    namespace TEXT PRIMARY KEY,max_bytes INTEGER NOT NULL,ttl_seconds REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS outbox(
                    id TEXT PRIMARY KEY,body TEXT,size INTEGER NOT NULL,
                    created REAL NOT NULL,endpoint TEXT NOT NULL,namespace TEXT NOT NULL,
                    kind TEXT NOT NULL,snapshot_key TEXT,sequence INTEGER,
                    status TEXT NOT NULL DEFAULT 'pending',
                    lease_owner TEXT,lease_until REAL NOT NULL DEFAULT 0,
                    next_attempt REAL NOT NULL DEFAULT 0,attempts INTEGER NOT NULL DEFAULT 0,
                    finalized REAL);
                CREATE INDEX IF NOT EXISTS ready ON outbox(endpoint,namespace,status,next_attempt);
                CREATE INDEX IF NOT EXISTS retention ON outbox(status,created);
                CREATE INDEX IF NOT EXISTS namespace_queue ON outbox(namespace,status,created);
                CREATE INDEX IF NOT EXISTS snapshot_versions ON outbox(snapshot_key,status,sequence);
            """)
            db.execute("BEGIN IMMEDIATE")
            # Upgrade development databases without erasing queues or cumulative counters.
            columns = {row[1] for row in db.execute("PRAGMA table_info(outbox)")}
            if "finalized" not in columns:
                db.execute("ALTER TABLE outbox ADD COLUMN finalized REAL")
            columns = {row[1] for row in db.execute("PRAGMA table_info(snapshots)")}
            for column in ("namespace", "session"):
                if column not in columns:
                    db.execute(f"ALTER TABLE snapshots ADD COLUMN {column} TEXT")
            db.execute("INSERT OR IGNORE INTO meta VALUES('install_id',?)", (str(uuid4()),))
            self.install_id = db.execute(
                "SELECT value FROM meta WHERE key='install_id'"
            ).fetchone()[0]

    @contextmanager
    def connection(self, *, deadline=None):
        with sqlite_guard(deadline=deadline), self._connection(deadline=deadline) as db:
            yield db

    @contextmanager
    def _connection(self, *, deadline=None):
        timeout = self.busy_timeout
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("local state deadline expired")
            timeout = min(timeout, remaining)
        db = sqlite3.connect(self.path, timeout=timeout)
        db.row_factory = sqlite3.Row
        try:
            if deadline is not None:
                db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            # These are connection settings, not just initialization preferences.
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={DATABASE_MAX_BYTES // page_size}")
            db.execute("PRAGMA journal_size_limit=1048576")
            db.execute("PRAGMA wal_autocheckpoint=256")
            wal = Path(str(self.path) + "-wal")
            if wal.exists() and wal.stat().st_size > WAL_CHECKPOINT_BYTES:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                if wal.exists() and wal.stat().st_size > WAL_CHECKPOINT_BYTES:
                    raise sqlite3.OperationalError(
                        "SEAL WAL limit reached; active reader prevents checkpoint"
                    )
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _meta(db, key, increment=0):
        db.execute("INSERT OR IGNORE INTO meta VALUES(?, '0')", (key,))
        if increment:
            db.execute(
                "UPDATE meta SET value=CAST(value AS INTEGER)+? WHERE key=?", (increment, key)
            )
        return int(db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()[0])

    @staticmethod
    def namespace(base):
        return canonical_json([base["stack_id"], base["project_id"]])

    def _policy(self, db, namespace, *, producer=False):
        row = db.execute("SELECT * FROM policies WHERE namespace=?", (namespace,)).fetchone()
        if row is None:
            maximum = self.max_bytes if self.max_bytes is not None else DEFAULT_MAX_BYTES
            ttl = self.ttl_seconds if self.ttl_seconds is not None else DEFAULT_TTL
            if not isinstance(maximum, int) or maximum <= 0 or ttl <= 0:
                raise ValueError("invalid namespace retention policy")
            db.execute("INSERT INTO policies VALUES(?,?,?)", (namespace, maximum, ttl))
            return maximum, ttl
        if producer and (
            (self.max_bytes is not None and self.max_bytes != row["max_bytes"])
            or (self.ttl_seconds is not None and self.ttl_seconds != row["ttl_seconds"])
        ):
            raise ValueError("POLICY_CONFLICT: namespace already has a different retention policy")
        return row["max_bytes"], row["ttl_seconds"]

    def _register_session(self, db, base):
        pid = os.getpid()
        if self._process_identity is None or self._process_identity[0] != pid:
            self._process_identity = (pid, psutil.Process(pid).create_time())
        db.execute(
            "INSERT OR IGNORE INTO sessions VALUES(?,?,?)",
            (base["process_session_id"], *self._process_identity),
        )

    @staticmethod
    def _ended(pid, birth):
        try:
            process = psutil.Process(pid)
            return process.create_time() != birth or not process.is_running()
        except psutil.NoSuchProcess:
            return True
        except (psutil.AccessDenied, OSError):
            return False  # Uncertainty never authorizes deleting cumulative state.

    def _dispose(self, db, row, status, counter=None):
        db.execute(
            "UPDATE outbox SET status=?,body=NULL,size=0,lease_owner=NULL,lease_until=0,finalized=? WHERE id=?",
            (status, time.time(), row["id"]),
        )
        if counter:
            self._meta(db, row["namespace"] + ":" + counter, 1)

    def _insert(self, db, record, endpoint, namespace, *, deadline=None):
        _check_deadline(deadline)
        validate_record(record)
        if self.namespace(record) != namespace:
            raise ValueError("record namespace does not match transaction")
        body = canonical_json(record)
        size = len(body.encode())
        maximum, _ = self._policy(db, namespace)
        key = record_key(record)
        sequence = record["payload"].get("sequence")
        total = db.execute(
            "SELECT COALESCE(SUM(size),0) FROM outbox WHERE namespace=? AND status='pending'",
            (namespace,),
        ).fetchone()[0]
        if total + size > maximum:
            # First replace obsolete cumulative records, never results or leased records.
            if sequence is not None:
                obsolete = db.execute(
                    "SELECT * FROM outbox WHERE namespace=? AND snapshot_key=? AND status='pending' AND sequence<? AND lease_until<=? ORDER BY created,id LIMIT ?",
                    (namespace, key, sequence, time.time(), MAINTENANCE_ROWS),
                ).fetchall()
                for row in obsolete:
                    _check_deadline(deadline)
                    self._dispose(db, row, "superseded")
                    total -= row["size"]
            if total + size > maximum:
                obsolete = db.execute(
                    "SELECT old.* FROM outbox old WHERE old.namespace=? "
                    "AND old.status='pending' AND old.lease_until<=? "
                    "AND old.sequence IS NOT NULL AND EXISTS ("
                    "SELECT 1 FROM outbox newer WHERE newer.namespace=old.namespace "
                    "AND newer.snapshot_key=old.snapshot_key AND newer.status='pending' "
                    "AND newer.sequence>old.sequence) ORDER BY old.created,old.id LIMIT ?",
                    (namespace, time.time(), MAINTENANCE_ROWS),
                ).fetchall()
                for row in obsolete:
                    _check_deadline(deadline)
                    self._dispose(db, row, "superseded")
                    total -= row["size"]
                    if total + size <= maximum:
                        break
            if total + size > maximum:
                victims = db.execute(
                    "SELECT * FROM outbox WHERE namespace=? AND status='pending' AND lease_until<=? ORDER BY created,id LIMIT ?",
                    (namespace, time.time(), MAINTENANCE_ROWS),
                ).fetchall()
                for row in victims:
                    _check_deadline(deadline)
                    self._dispose(db, row, "dropped", "dropped_records")
                    total -= row["size"]
                    if total + size <= maximum:
                        break
        accepted = total + size <= maximum
        db.execute(
            "INSERT INTO outbox(id,body,size,created,endpoint,namespace,kind,snapshot_key,sequence,status,finalized) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                record["record_id"],
                body if accepted else None,
                size if accepted else 0,
                time.time(),
                endpoint,
                namespace,
                record["kind"],
                key,
                sequence,
                "pending" if accepted else "dropped",
                None if accepted else time.time(),
            ),
        )
        if not accepted:
            self._meta(db, namespace + ":dropped_records", 1)

    def commit(
        self, base: dict, endpoint: str, deltas: dict, results: list[dict], *, deadline=None
    ) -> list[str]:
        ids = []
        namespace = self.namespace(base)
        with self.connection(deadline=deadline) as db:
            db.execute("BEGIN IMMEDIATE")
            self._policy(db, namespace, producer=True)
            self._maintain(db, namespace, deadline=deadline)
            self._register_session(db, base)
            for (feature, day), delta in deltas.items():
                _check_deadline(deadline)
                record = dict(
                    base,
                    record_id=str(uuid4()),
                    kind="usage_snapshot",
                    feature_id=feature,
                    occurred_at=utc_now(),
                    payload={"day": day},
                )
                key = record_key(record)
                old = db.execute("SELECT body FROM snapshots WHERE key=?", (key,)).fetchone()
                counts = (
                    json.loads(old["body"])["payload"]
                    if old
                    else {
                        "day": day,
                        "sequence": 0,
                        "started": 0,
                        "succeeded": 0,
                        "failed": 0,
                        "duration_ms_sum": 0.0,
                        "last_called_at": delta["last_called_at"],
                    }
                )
                counts["sequence"] += 1
                for name in ("started", "succeeded", "failed", "duration_ms_sum"):
                    counts[name] += delta[name]
                counts["last_called_at"] = max(counts["last_called_at"], delta["last_called_at"])
                record["payload"] = counts
                self._insert(db, record, endpoint, namespace, deadline=deadline)
                db.execute(
                    "INSERT OR REPLACE INTO snapshots(key,body,updated,namespace,session) VALUES(?,?,?,?,?)",
                    (
                        key,
                        canonical_json(record),
                        time.time(),
                        namespace,
                        base["process_session_id"],
                    ),
                )
                ids.append(record["record_id"])
            for record in results:
                self._insert(db, record, endpoint, namespace, deadline=deadline)
                ids.append(record["record_id"])
        return ids

    def _maintain(self, db, namespace, *, deadline=None):
        _check_deadline(deadline)
        now = time.time()
        _, ttl = self._policy(db, namespace)
        expired = db.execute(
            "SELECT id,namespace FROM outbox WHERE namespace=? AND status='pending' AND created<? AND lease_until<=? ORDER BY created,id LIMIT ?",
            (namespace, now - ttl, now, MAINTENANCE_ROWS),
        ).fetchall()
        for row in expired:
            _check_deadline(deadline)
            self._dispose(db, row, "dropped", "dropped_records")
        # Receipt age starts at ACK/drop/quarantine, not the original event creation.
        db.execute(
            "UPDATE outbox SET finalized=? WHERE id IN (SELECT id FROM outbox WHERE namespace=? AND status!='pending' AND finalized IS NULL LIMIT ?)",
            (now, namespace, MAINTENANCE_ROWS),
        )
        db.execute(
            "DELETE FROM outbox WHERE id IN (SELECT id FROM outbox WHERE namespace=? AND status!='pending' AND finalized<? LIMIT ?)",
            (namespace, now - RECEIPT_SECONDS, MAINTENANCE_ROWS),
        )
        # Migrate old snapshot metadata in bounded chunks. Unknown owners are retained.
        for row in db.execute(
            "SELECT key,body FROM snapshots WHERE namespace IS NULL LIMIT 32"
        ).fetchall():
            record = json.loads(row["body"])
            db.execute(
                "UPDATE snapshots SET namespace=?,session=? WHERE key=?",
                (self.namespace(record), record["process_session_id"], row["key"]),
            )
        cursor_key = namespace + ":gc_cursor"
        cursor = db.execute("SELECT value FROM meta WHERE key=?", (cursor_key,)).fetchone()
        rows = db.execute(
            "SELECT s.key,p.pid,p.birth FROM snapshots s JOIN sessions p ON s.session=p.session WHERE s.namespace=? AND s.updated<? AND s.key>? ORDER BY s.key LIMIT 32",
            (namespace, now - ttl, cursor[0] if cursor else ""),
        ).fetchall()
        for row in rows:
            _check_deadline(deadline)
            if self._ended(row["pid"], row["birth"]):
                db.execute(
                    "DELETE FROM snapshots WHERE key=? AND NOT EXISTS(SELECT 1 FROM outbox WHERE snapshot_key=? AND status='pending')",
                    (row["key"], row["key"]),
                )
        db.execute(
            "INSERT OR REPLACE INTO meta VALUES(?,?)", (cursor_key, rows[-1]["key"] if rows else "")
        )
        db.execute(
            "DELETE FROM sessions WHERE session IN (SELECT session FROM sessions WHERE NOT EXISTS(SELECT 1 FROM snapshots WHERE snapshots.session=sessions.session) LIMIT 32)"
        )
        db.execute("PRAGMA incremental_vacuum(32)")

    def claim(self, endpoint, namespace, owner, *, limit=64, lease_seconds=15.0, deadline=None):
        now = time.time()
        with self.connection(deadline=deadline) as db:
            db.execute("BEGIN IMMEDIATE")
            self._maintain(db, namespace, deadline=deadline)
            _, ttl = self._policy(db, namespace)
            rows = db.execute(
                "SELECT * FROM outbox WHERE endpoint=? AND namespace=? AND status='pending' AND next_attempt<=? AND lease_until<=? AND created>=? ORDER BY created,id LIMIT ?",
                (endpoint, namespace, now, now, now - ttl, min(limit, 64)),
            ).fetchall()
            chosen, total = [], 0
            for row in rows:
                if total + row["size"] > 768 * 1024:
                    break
                chosen.append(row)
                total += row["size"]
            for row in chosen:
                _check_deadline(deadline)
                db.execute(
                    "UPDATE outbox SET lease_owner=?,lease_until=? WHERE id=?",
                    (owner, now + lease_seconds, row["id"]),
                )
        return [(row["id"], json.loads(row["body"])) for row in chosen]

    def finish(self, ids, owner, *, status="ack", delay=0.0, error=None, deadline=None):
        if status not in ("ack", "retry", "quarantined"):
            raise ValueError("unsupported send outcome")
        with self.connection(deadline=deadline) as db:
            db.execute("BEGIN IMMEDIATE")
            for record_id in ids:
                _check_deadline(deadline)
                row = db.execute(
                    "SELECT * FROM outbox WHERE id=? AND status='pending' AND lease_owner=?",
                    (record_id, owner),
                ).fetchone()
                if not row:
                    continue
                if status == "retry":
                    db.execute(
                        "UPDATE outbox SET lease_owner=NULL,lease_until=0,next_attempt=?,attempts=attempts+1 WHERE id=?",
                        (time.time() + delay, record_id),
                    )
                else:
                    self._dispose(
                        db, row, status, "quarantined_records" if status == "quarantined" else None
                    )
                if error:
                    db.execute(
                        "INSERT OR REPLACE INTO meta VALUES(?,?)",
                        (row["namespace"] + ":last_error_code", error),
                    )
                elif status == "ack":
                    db.execute(
                        "DELETE FROM meta WHERE key=?", (row["namespace"] + ":last_error_code",)
                    )

    def note_drops(self, namespace, count, error="MEMORY_LIMIT", *, deadline=None):
        if type(count) is not int or count < 0:
            raise ValueError("drop count must be a nonnegative integer")
        with self.connection(deadline=deadline) as db:
            db.execute("BEGIN IMMEDIATE")
            self._meta(db, namespace + ":dropped_records", count)
            db.execute(
                "INSERT OR REPLACE INTO meta VALUES(?,?)", (namespace + ":last_error_code", error)
            )

    def release(self, owner, *, deadline=None):
        with self.connection(deadline=deadline) as db:
            db.execute(
                "UPDATE outbox SET lease_owner=NULL,lease_until=0 WHERE lease_owner=?", (owner,)
            )

    def pending_ids(self, endpoint, namespace, *, deadline=None):
        with self.connection(deadline=deadline) as db:
            return {
                row[0]
                for row in db.execute(
                    "SELECT id FROM outbox WHERE endpoint=? AND namespace=? AND status='pending'",
                    (endpoint, namespace),
                )
            }

    def statuses(self, ids, *, deadline=None):
        result = {}
        with self.connection(deadline=deadline) as db:
            items = list(ids)
            for start in range(0, len(items), 500):
                _check_deadline(deadline)
                batch = items[start : start + 500]
                if batch:
                    query = (
                        "SELECT id,status FROM outbox WHERE id IN ("
                        + ",".join("?" for _ in batch)
                        + ")"
                    )
                    result.update(dict(db.execute(query, batch).fetchall()))
        return result

    def _status(self, db, namespace):
        row = db.execute(
            "SELECT COUNT(*),COALESCE(SUM(size),0) FROM outbox WHERE namespace=? AND status='pending' AND kind!='telemetry_health'",
            (namespace,),
        ).fetchone()
        error = db.execute(
            "SELECT value FROM meta WHERE key=?", (namespace + ":last_error_code",)
        ).fetchone()
        return {
            "queue_records": row[0],
            "queue_bytes": row[1],
            "dropped_records": self._meta(db, namespace + ":dropped_records"),
            "quarantined_records": self._meta(db, namespace + ":quarantined_records"),
            "last_error_code": error[0] if error else None,
        }

    def status(self, namespace, *, deadline=None):
        with self.connection(deadline=deadline) as db:
            return self._status(db, namespace)

    def health(self, base, endpoint, *, deadline=None):
        namespace = self.namespace(base)
        with self.connection(deadline=deadline) as db:
            db.execute("BEGIN IMMEDIATE")
            self._policy(db, namespace, producer=True)
            self._maintain(db, namespace, deadline=deadline)
            self._register_session(db, base)
            payload = self._status(db, namespace)
            payload["sequence"] = self._meta(db, namespace + ":health_sequence", 1)
            record = dict(
                base,
                record_id=str(uuid4()),
                kind="telemetry_health",
                feature_id=None,
                occurred_at=utc_now(),
                payload=payload,
            )
            self._insert(db, record, endpoint, namespace, deadline=deadline)
        return record["record_id"]
