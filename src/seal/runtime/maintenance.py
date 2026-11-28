"""Explicit, deadline-bounded maintenance without importing business libraries."""

from __future__ import annotations

import json
import os
import queue
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from platformdirs import user_state_path

from seal.records import finite_number
from seal.runtime.outbox import Outbox, sqlite_guard
from seal.runtime.sender import Sender

MAX_SEND_WORKERS = 4


def state_root(value=None):
    return Path(value or os.environ.get("SEAL_STATE_DIR") or user_state_path("seal"))


def _remaining(deadline):
    if deadline is None:
        return 0.05
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("queue maintenance deadline expired")
    return remaining


def discover(root, *, deadline=None, pending_only=False):
    """Load each stack once; an inspection never overwrites persisted policies."""
    root = state_root(root).resolve()
    for path in root.glob("*/telemetry.sqlite3"):
        with sqlite_guard(deadline=deadline):
            remaining = _remaining(deadline)
            db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=min(0.05, remaining))
            try:
                if deadline is not None:
                    db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
                query = "SELECT DISTINCT namespace,endpoint FROM outbox"
                if pending_only:
                    query += " WHERE status='pending'"
                rows = db.execute(query).fetchall()
            finally:
                db.close()
        box = None
        known_stack = None
        for namespace, endpoint in rows:
            _remaining(deadline)
            stack, project = json.loads(namespace)
            if box is None:
                box = Outbox(root, stack, deadline=deadline)
                known_stack = stack
            if box.namespace({"stack_id": stack, "project_id": project}) != namespace:
                raise ValueError("invalid state namespace")
            if box.path.resolve() != path.resolve() or stack != known_stack:
                raise ValueError("state namespace does not match directory")
            yield box, namespace, endpoint, stack, project


def queue_status(root=None):
    queues = []
    seen = set()
    for box, namespace, _, stack, project in discover(root):
        if (stack, project) not in seen:
            seen.add((stack, project))
            queues.append({"stack_id": stack, "project_id": project, **box.status(namespace)})
    return {
        "queues": queues,
        "pending_records": sum(q["queue_records"] for q in queues),
        "dropped_records": sum(q["dropped_records"] for q in queues),
        "quarantined_records": sum(q["quarantined_records"] for q in queues),
    }


@dataclass
class _Outcome:
    done: threading.Event = field(default_factory=threading.Event)
    confirmed: bool = False
    error: Exception | None = None
    finished_at: float = 0.0


def _flush_job(box, sender, remaining_ids, stop, deadline):
    lost = False
    while remaining_ids and not stop.is_set():
        _remaining(deadline)
        states = box.statuses(remaining_ids, deadline=deadline)
        for record_id, status in states.items():
            if status == "ack":
                remaining_ids.discard(record_id)
            elif status != "pending":
                # A rejected/dropped record never becomes a successful ACK, but
                # it must not prevent other records reaching the receiver.
                lost = True
                remaining_ids.discard(record_id)
        missing = remaining_ids.difference(states)
        if missing:
            lost = True
            remaining_ids.difference_update(missing)
        if remaining_ids:
            sender.cycle(stop, budget=min(3.0, _remaining(deadline)))
            if sender.paused_until >= deadline:
                return False
            stop.wait(min(0.02, max(0.0, deadline - time.monotonic())))
    return not remaining_ids and not lost and not stop.is_set()


def _flush_worker(root, deadline, stop, outcome):
    jobs = queue.Queue()
    workers_done = threading.Event()
    lock = threading.Lock()
    completed = 0
    successful = True
    first_error = None

    def work():
        nonlocal completed, successful, first_error
        while not stop.is_set() and time.monotonic() < deadline:
            try:
                box, sender, ids = jobs.get_nowait()
            except queue.Empty:
                return
            ok = False
            error = None
            try:
                ok = _flush_job(box, sender, ids, stop, deadline)
            except (TimeoutError, sqlite3.OperationalError) as exc:
                if time.monotonic() < deadline:
                    error = exc
            except Exception as exc:  # noqa: BLE001 - report worker failures to the CLI caller
                error = exc
            finally:
                with lock:
                    completed += 1
                    successful &= ok
                    if error is not None and first_error is None:
                        first_error = error
                    if completed == count or first_error is not None:
                        workers_done.set()
                # Cleanup runs in this daemon, never on the waiting CLI thread.
                # If it cannot finish, the durable lease expires naturally.
                try:
                    box.release(sender.owner, deadline=time.monotonic() + 0.05)
                except (TimeoutError, sqlite3.Error):
                    pass

    try:
        for box, namespace, endpoint, _, _ in discover(root, deadline=deadline, pending_only=True):
            ids = box.pending_ids(endpoint, namespace, deadline=deadline)
            if ids:
                sender = Sender(box, endpoint, namespace, token=os.environ.get("SEAL_INGEST_TOKEN"))
                jobs.put((box, sender, ids))
        count = jobs.qsize()
        if count == 0:
            outcome.confirmed = True
            return
        for index in range(min(MAX_SEND_WORKERS, count)):
            threading.Thread(target=work, name=f"seal-flush-{index}", daemon=True).start()
        workers_done.wait(max(0.0, deadline - time.monotonic()))
        with lock:
            outcome.error = first_error
            outcome.confirmed = completed == count and successful and first_error is None
    except TimeoutError:
        pass
    except Exception as exc:  # noqa: BLE001 - discovery errors must reach the CLI
        outcome.error = exc
    finally:
        stop.set()
        outcome.finished_at = time.monotonic()
        outcome.done.set()


def flush_pending(root=None, timeout=3.0):
    """Return by the wall-clock deadline; only durable receiver ACKs mean True.

    Network read timeouts do not bound a drip-fed HTTP body. All I/O therefore
    runs in daemon workers, with at most four concurrent senders per invocation.
    A timed-out CLI can exit even if a request is in flight; its lease survives
    and expires, and an eventual duplicate delivery is safe at the receiver.
    """
    if not finite_number(timeout) or timeout < 0:
        raise ValueError("timeout must be finite and nonnegative")
    if timeout == 0 or os.environ.get("SEAL_TELEMETRY", "").lower() == "off":
        return False
    deadline = time.monotonic() + timeout
    stop = threading.Event()
    outcome = _Outcome()
    threading.Thread(
        target=_flush_worker, args=(root, deadline, stop, outcome), name="seal-flush", daemon=True
    ).start()
    outcome.done.wait(max(0.0, deadline - time.monotonic()))
    stop.set()
    if not outcome.done.is_set() or outcome.finished_at > deadline:
        return False
    if outcome.error is not None:
        raise outcome.error
    return outcome.confirmed
