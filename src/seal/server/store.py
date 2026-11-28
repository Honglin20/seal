"""SQLite transactions and idempotency, independent of HTTP or presentation."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from seal.records import canonical_json, record_key, timestamp, utc_now, validate_record


class RecordConflict(ValueError):
    """An identity or cumulative sequence was reused inconsistently."""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    record_id TEXT PRIMARY KEY, digest TEXT NOT NULL, kind TEXT NOT NULL,
    record_key TEXT NOT NULL, sequence INTEGER, payload_digest TEXT NOT NULL,
    stack_id TEXT NOT NULL, project_id TEXT NOT NULL, version TEXT NOT NULL,
    install_id TEXT NOT NULL, process_session_id TEXT NOT NULL, feature_id TEXT,
    day TEXT NOT NULL, occurred_at TEXT NOT NULL, received_at TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS record_sequence ON records(kind, record_key, sequence);
CREATE INDEX IF NOT EXISTS record_query ON records(kind, day, stack_id, project_id);
CREATE INDEX IF NOT EXISTS result_order ON records(kind, occurred_at DESC, record_id);
CREATE TABLE IF NOT EXISTS current_records (
    kind TEXT NOT NULL, record_key TEXT NOT NULL, record_id TEXT NOT NULL,
    PRIMARY KEY(kind, record_key), FOREIGN KEY(record_id) REFERENCES records(record_id)
);
"""


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Store:
    """A single-node ledger. Each operation owns its connection and transaction."""

    def __init__(self, database_path: str | Path):
        self.path = Path(database_path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(_SCHEMA)
            connection.commit()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        # A streamed export may resume on another worker thread. Connections are
        # operation-owned and never used concurrently, even in that case.
        connection = sqlite3.connect(self.path, timeout=3.0, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Keep multi-query responses on one consistent database snapshot."""
        with self.connect() as connection:
            connection.execute("BEGIN")
            yield connection

    def ingest(self, records: Sequence[dict]) -> None:
        """Return only after the entire batch commits; exceptions roll it back."""
        prepared = []
        for record in records:
            validate_record(record)
            body = canonical_json(record)
            prepared.append((record, body, _digest(body)))
        received_at = utc_now()
        with self.connect() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                for record, body, digest in prepared:
                    self._insert(connection, record, body, digest, received_at)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    @staticmethod
    def _insert(
        connection: sqlite3.Connection, record: dict, body: str, digest: str, received_at: str
    ) -> None:
        previous = connection.execute(
            "SELECT digest FROM records WHERE record_id=?", (record["record_id"],)
        ).fetchone()
        if previous:
            if previous["digest"] != digest:
                raise RecordConflict("record_id already contains different content")
            return

        kind = record["kind"]
        key = record_key(record)
        payload = record["payload"]
        sequence = payload.get("sequence")
        payload_digest = _digest(canonical_json(payload))
        current = None
        if sequence is not None:
            # Inspect history too: an old sequence cannot evade conflict checks.
            same_sequence = connection.execute(
                "SELECT payload_digest FROM records WHERE kind=? AND record_key=? AND sequence=? LIMIT 1",
                (kind, key, sequence),
            ).fetchone()
            if same_sequence and same_sequence["payload_digest"] != payload_digest:
                raise RecordConflict("sequence already contains different payload")
            current = connection.execute(
                "SELECT r.sequence,r.version,r.body FROM current_records c "
                "JOIN records r ON r.record_id=c.record_id WHERE c.kind=? AND c.record_key=?",
                (kind, key),
            ).fetchone()
            if current:
                old = json.loads(current["body"])["payload"]
                if kind == "usage_snapshot" and current["version"] != record["version"]:
                    raise RecordConflict("a usage build identity cannot change its version")
                if sequence > current["sequence"]:
                    cumulative = (
                        ("started", "succeeded", "failed", "duration_ms_sum")
                        if kind == "usage_snapshot"
                        else ("dropped_records", "quarantined_records")
                    )
                    if any(payload[name] < old[name] for name in cumulative):
                        raise RecordConflict(
                            "cumulative values cannot decrease at a newer sequence"
                        )

        occurred = timestamp(record["occurred_at"])
        day = payload["day"] if kind == "usage_snapshot" else occurred.date().isoformat()
        occurred_at = occurred.isoformat(timespec="microseconds").replace("+00:00", "Z")
        connection.execute(
            "INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                record["record_id"],
                digest,
                kind,
                key,
                sequence,
                payload_digest,
                record["stack_id"],
                record["project_id"],
                record["version"],
                record["install_id"],
                record["process_session_id"],
                record["feature_id"],
                day,
                occurred_at,
                received_at,
                body,
            ),
        )
        if sequence is not None and (current is None or sequence > current["sequence"]):
            connection.execute(
                "INSERT INTO current_records VALUES(?,?,?) ON CONFLICT(kind,record_key) "
                "DO UPDATE SET record_id=excluded.record_id",
                (kind, key, record["record_id"]),
            )
