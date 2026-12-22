"""Lazy per-client lifecycle, checkpoints and synchronous instrumentation."""

from __future__ import annotations

import atexit
import functools
import inspect
import logging
import os
import re
import threading
import time
import weakref
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from platformdirs import user_state_path

from seal.identity import process_session
from seal.records import (
    Metric,
    canonical_json,
    finite_number,
    identifier,
    scalar,
    utc_now,
    validate_record,
)
from seal.runtime.outbox import Outbox
from seal.runtime.sender import Sender

_LOG = logging.getLogger("seal")
_CLIENTS = weakref.WeakSet()
_CHECKPOINT_RECORDS = 64
_CHECKPOINT_BYTES = 512 * 1024


def _shutdown():
    deadline = time.monotonic() + 2.0
    for client in list(_CLIENTS):
        if client._pid != os.getpid() or not client._activated:
            continue
        remaining = max(0.0, deadline - time.monotonic())
        if remaining:
            client.flush(timeout=min(0.5, remaining))
        client.close(timeout=max(0.0, deadline - time.monotonic()))


atexit.register(_shutdown)


@dataclass
class _Batch:
    sequence: int
    deltas: dict
    results: list


@dataclass(frozen=True)
class _BufferedResult:
    record: dict
    size: int


@dataclass(frozen=True)
class _Invocation:
    pid: int
    session: str
    day: str
    started_at: str
    clock: float


@dataclass
class _Watermark:
    batches: set
    ids: set
    deadline: float
    failed: bool = False
    success: bool = False
    event: threading.Event = field(default_factory=threading.Event)


class Client:
    """Explicit, lazy telemetry client. No network, files or threads on construction."""

    def __init__(
        self,
        *,
        project: str,
        stack: str,
        version: str,
        build_id: str,
        endpoint: str,
        state_dir=None,
        enabled: bool = True,
        checkpoint_interval: float = 5.0,
        send_interval: float = 30.0,
        checkpoint_changes: int = 1000,
        request_timeout: float = 3.0,
        max_queue_bytes: int = 50 * 1024**2,
        retention_seconds: float = 7 * 86400,
    ):
        for name, value in (
            ("project", project),
            ("stack", stack),
            ("version", version),
            ("build_id", build_id),
        ):
            identifier(value, name)
        url = urlsplit(endpoint)
        if (
            url.scheme not in ("http", "https")
            or not url.netloc
            or url.username
            or url.password
            or url.fragment
        ):
            raise ValueError("endpoint must be an HTTP(S) URL without credentials or fragment")
        if type(enabled) is not bool:
            raise ValueError("enabled must be bool")
        for name, value in (
            ("checkpoint_interval", checkpoint_interval),
            ("send_interval", send_interval),
            ("request_timeout", request_timeout),
            ("retention_seconds", retention_seconds),
        ):
            if not finite_number(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        for name, value in (
            ("checkpoint_changes", checkpoint_changes),
            ("max_queue_bytes", max_queue_bytes),
        ):
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        self.project = re.sub(r"[-_.]+", "-", project).lower()
        self.stack, self.version, self.build_id = stack, version, build_id
        self.endpoint, self.enabled = endpoint, enabled
        self.state_dir = Path(
            state_dir or os.environ.get("SEAL_STATE_DIR") or user_state_path("seal")
        )
        self.checkpoint_interval, self.send_interval = checkpoint_interval, send_interval
        self.checkpoint_changes, self.request_timeout = checkpoint_changes, request_timeout
        self.max_queue_bytes, self.retention_seconds = max_queue_bytes, retention_seconds
        self._closed = False
        self._reset_process()
        _CLIENTS.add(self)

    def _reset_process(self):
        self._pid = os.getpid()
        self._lock = threading.RLock()
        self._diagnostic_lock = threading.RLock()
        self._close_deadline = 0.0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._activated = False
        self._box = self._sender = self._base = None
        self._deltas, self._results = {}, []
        self._batches = deque()
        self._batch_sequence = 0
        self._checkpoint_limit = _CHECKPOINT_RECORDS
        self._watermarks = []
        self._pending_bytes = 0
        self._memory_drops = self._unreported_drops = 0
        self._drop_error = "MEMORY_LIMIT"
        self._terminal_failure = False
        self._seen, self._ids = set(), set()
        self._changes = 0
        self._last_checkpoint = time.monotonic()
        self._last_health = 0.0
        self._force_send = False
        self._retry_state_at = 0.0
        self._diagnostics = {}

    def _active(self):
        if self._pid != os.getpid():
            self._reset_process()
        return (
            self.enabled
            and os.environ.get("SEAL_TELEMETRY", "").lower() != "off"
            and not self._closed
        )

    def _diagnose(self, code):
        now = time.monotonic()
        with self._diagnostic_lock:
            previous = self._diagnostics.get(code, (0, 0))
            self._diagnostics[code] = (
                now if now - previous[0] >= 60 else previous[0],
                previous[1] + 1,
            )
        if not previous[1] or now - previous[0] >= 60:
            try:
                _LOG.warning("SEAL telemetry diagnostic: %s; business execution continues", code)
            except Exception:  # noqa: BLE001 - a host logging handler cannot replace business outcomes
                # The diagnostic count remains available through status().
                return

    def _lost(self, code):
        with self._diagnostic_lock:
            self._memory_drops += 1
            self._unreported_drops += 1
            self._drop_error = code
        self._diagnose(code)

    def _start_worker(self):
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="seal-sender", daemon=True)
            self._thread.start()

    def _ensure(self, *, force=False):
        if self._box is not None:
            return True
        if not force and time.monotonic() < self._retry_state_at:
            return False
        try:
            box = Outbox(
                self.state_dir,
                self.stack,
                max_bytes=self.max_queue_bytes,
                ttl_seconds=self.retention_seconds,
            )
            base = {
                "schema_version": 1,
                "stack_id": self.stack,
                "project_id": self.project,
                "version": self.version,
                "build_id": self.build_id,
                "install_id": box.install_id,
                "process_session_id": process_session(),
            }
            sender = Sender(
                box,
                self.endpoint,
                box.namespace(base),
                token=os.environ.get("SEAL_INGEST_TOKEN"),
                request_timeout=self.request_timeout,
            )
            self._box, self._base, self._sender = box, base, sender
            self._force_send = True
            return True
        except Exception:  # noqa: BLE001 - telemetry failures preserve business outcomes
            self._retry_state_at = time.monotonic() + self.checkpoint_interval
            self._diagnose("STATE_UNAVAILABLE")
            return False

    def _expire_watermarks(self):
        live = []
        for mark in self._watermarks:
            if mark.event.is_set():
                continue
            if time.monotonic() >= mark.deadline:
                mark.event.set()
            else:
                live.append(mark)
        self._watermarks = live

    def _seal(self):
        """Freeze a FIFO checkpoint; never merge across an active flush boundary."""
        self._expire_watermarks()
        if not self._deltas and not self._results:
            return
        protected = {seq for mark in self._watermarks for seq in mark.batches}
        if self._batches and self._batches[-1].sequence not in protected:
            batch = self._batches[-1]
            for key, delta in self._deltas.items():
                if key not in batch.deltas:
                    batch.deltas[key] = delta
                else:
                    previous = batch.deltas[key]
                    for name in ("started", "succeeded", "failed", "duration_ms_sum"):
                        previous[name] += delta[name]
                    previous["last_called_at"] = max(
                        previous["last_called_at"], delta["last_called_at"]
                    )
            batch.results.extend(self._results)
        else:
            self._batch_sequence += 1
            self._batches.append(_Batch(self._batch_sequence, self._deltas, self._results))
        self._deltas, self._results = {}, []
        self._changes = 0

    def _checkpoint(self, *, deadline=None, force=False):
        self._seal()
        if not self._batches and not self._unreported_drops:
            return True
        budget = None if deadline is None else max(0.0, deadline - time.monotonic())
        initializing = self._box is None
        if not self._ensure(force=force):
            return False
        if initializing and budget is not None:
            # Cold SQLite creation (WAL + schema) on Linux fsync disks can consume
            # the entire 50ms budget before the first commit even begins.
            deadline = time.monotonic() + budget
        selected = 0
        try:
            with self._diagnostic_lock:
                unreported = self._unreported_drops
                drop_error = self._drop_error
            if unreported:
                self._box.note_drops(
                    self._box.namespace(self._base), unreported, drop_error, deadline=deadline
                )
                with self._diagnostic_lock:
                    self._unreported_drops -= unreported
            if not self._batches:
                return True
            batch = self._batches[0]
            # A persistence outage can merge many calls into one logical batch.
            # Its flush boundary stays intact while short transactions make
            # bounded progress through both usage keys and result payloads.
            deltas = dict(islice(batch.deltas.items(), self._checkpoint_limit))
            results = []
            size = 0
            for item in islice(batch.results, self._checkpoint_limit - len(deltas)):
                if results and size + item.size > _CHECKPOINT_BYTES:
                    break
                results.append(item)
                size += item.size
            records = [dict(self._base, **item.record) for item in results]
            selected = len(deltas) + len(results)
            started = time.monotonic()
            ids = self._box.commit(self._base, self.endpoint, deltas, records, deadline=deadline)
            self._ids.update(ids)
            for key in deltas:
                del batch.deltas[key]
            del batch.results[: len(results)]
            self._pending_bytes -= size
            complete = not batch.deltas and not batch.results
            if complete:
                self._batches.popleft()
            for mark in self._watermarks:
                if batch.sequence in mark.batches:
                    mark.ids.update(ids)
                    if complete:
                        mark.batches.remove(batch.sequence)
            if (
                selected == self._checkpoint_limit
                and deadline is not None
                and time.monotonic() - started < (deadline - started) / 2
            ):
                self._checkpoint_limit = min(_CHECKPOINT_RECORDS, 2 * self._checkpoint_limit)
            self._last_checkpoint = time.monotonic()
            if len(self._ids) >= 64 or self._watermarks:
                self._force_send = True
                self._wake.set()
            return True
        except ValueError as exc:
            self._diagnose(
                "POLICY_CONFLICT"
                if str(exc).startswith("POLICY_CONFLICT")
                else "PERSISTENCE_FAILED"
            )
            return False
        except Exception:  # noqa: BLE001 - retryable records remain in the FIFO
            if selected > 1 and deadline is not None and time.monotonic() >= deadline:
                self._checkpoint_limit = max(1, selected // 2)
            self._diagnose("PERSISTENCE_FAILED")
            return False

    def _delta(self, feature, day, started_at):
        return self._deltas.setdefault(
            (feature, day),
            {
                "started": 0,
                "succeeded": 0,
                "failed": 0,
                "duration_ms_sum": 0.0,
                "last_called_at": started_at,
            },
        )

    def _begin(self, feature):
        if not self._lock.acquire(timeout=1.0):
            self._lost("CLIENT_BUSY")
            return None
        try:
            if not self._active():
                return None
            self._activated = True
            stamp = utc_now()
            day = stamp[:10]
            delta = self._delta(feature, day, stamp)
            delta["started"] += 1
            delta["last_called_at"] = stamp
            self._changes += 1
            key = (feature, day)
            if key not in self._seen or self._changes >= self.checkpoint_changes:
                self._checkpoint(deadline=time.monotonic() + 0.05)
            self._seen.add(key)
            self._start_worker()
            self._wake.set()
            return _Invocation(self._pid, process_session(), day, stamp, time.perf_counter())
        except Exception:  # noqa: BLE001 - telemetry failures preserve business outcomes
            self._lost("RECORDING_FAILED")
            return None
        finally:
            self._lock.release()

    def _owns_invocation(self, handle):
        if handle is None:
            return False
        pid = os.getpid()
        if self._pid != pid:
            # A fork may happen inside the business function. Its inherited locks
            # can belong to vanished parent threads, so replace them before use.
            self._reset_process()
        return handle.pid == pid and handle.session == process_session()

    def _finish(self, feature, handle, succeeded, result_payload=None):
        if not self._owns_invocation(handle):
            return
        if not self._lock.acquire(timeout=1.0):
            self._lost("CLIENT_BUSY")
            return
        try:
            if not self._active():
                return
            delta = self._delta(feature, handle.day, handle.started_at)
            delta["succeeded" if succeeded else "failed"] += 1
            delta["duration_ms_sum"] += max(0, (time.perf_counter() - handle.clock) * 1000)
            self._changes += 1
            if result_payload is not None:
                record = {
                    "record_id": str(uuid4()),
                    "kind": "evaluation_result",
                    "occurred_at": utc_now(),
                    "feature_id": feature,
                    "payload": result_payload,
                }
                validation_base = self._base or {
                    "schema_version": 1,
                    "stack_id": self.stack,
                    "project_id": self.project,
                    "version": self.version,
                    "build_id": self.build_id,
                    "install_id": str(uuid4()),
                    "process_session_id": process_session(),
                }
                try:
                    validate_record(dict(validation_base, **record))
                    size = len(canonical_json(record).encode()) + 512
                except ValueError:
                    self._lost("INVALID_RESULT_RECORD")
                    size = None
                if size is None:
                    pass
                elif self._pending_bytes + size <= self.max_queue_bytes:
                    self._results.append(_BufferedResult(record, size))
                    self._pending_bytes += size
                else:
                    self._lost("MEMORY_LIMIT")
            if result_payload is not None or self._changes >= self.checkpoint_changes:
                self._checkpoint(deadline=time.monotonic() + 0.05)
        except Exception:  # noqa: BLE001 - telemetry failures preserve business outcomes
            self._lost("RECORDING_FAILED")
        finally:
            self._lock.release()

    def track(self, feature: str, *, results=(), tags=(), comparison_keys=(), extractor=None):
        identifier(feature, "feature")
        metrics = (
            dict(results) if isinstance(results, Mapping) else {name: Metric() for name in results}
        )
        if len(metrics) > 32 or len(tags) > 32:
            raise ValueError("at most 32 result metrics and tags are supported")
        for name, descriptor in metrics.items():
            identifier(name, "metric name", 64)
            if not isinstance(descriptor, Metric):
                raise TypeError("results mapping values must be Metric objects")
            if descriptor.baseline is not None and (
                descriptor.baseline not in metrics or descriptor.baseline == name
            ):
                raise ValueError("baseline must refer to another declared metric")
        tags, comparison_keys = tuple(tags), tuple(comparison_keys)
        for key in tags + comparison_keys:
            identifier(key, "tag name", 64)
        if len(set(tags)) != len(tags) or len(set(comparison_keys)) != len(comparison_keys):
            raise ValueError("duplicate tag or comparison key")
        if not set(comparison_keys).issubset(tags):
            raise ValueError("comparison_keys must be a subset of tags")
        if extractor is not None and not callable(extractor):
            raise ValueError("extractor must be callable")
        descriptors = {name: item.to_dict() for name, item in metrics.items()}

        def decorate(function):
            if (
                inspect.iscoroutinefunction(function)
                or inspect.isgeneratorfunction(function)
                or inspect.isasyncgenfunction(function)
            ):
                raise TypeError(
                    "SEAL track supports synchronous functions and instance methods only"
                )
            signature = inspect.signature(function)
            if not set(tags).issubset(signature.parameters):
                raise ValueError("tags must name explicitly declared function parameters")

            @functools.wraps(function)
            def wrapper(*args, **kwargs):
                if not self._active():
                    if self._closed:
                        self._diagnose("CLIENT_CLOSED")
                    return function(*args, **kwargs)
                try:
                    bound = signature.bind(*args, **kwargs)
                    bound.apply_defaults()
                except TypeError:
                    return function(*args, **kwargs)
                handle = self._begin(feature)
                try:
                    value = function(*args, **kwargs)
                except BaseException:
                    self._finish(feature, handle, False)
                    raise
                payload = None
                if metrics and self._owns_invocation(handle):
                    payload = self._extract(
                        value,
                        bound.arguments,
                        metrics,
                        descriptors,
                        tags,
                        comparison_keys,
                        extractor,
                    )
                self._finish(feature, handle, True, payload)
                return value

            return wrapper

        return decorate

    def _extract(self, value, arguments, metrics, descriptors, tags, comparison_keys, extractor):
        values, collected, issues = {}, {}, []
        try:
            output = extractor(value) if extractor else value
            if not isinstance(output, Mapping):
                issues.append("RESULT_NOT_MAPPING")
                output = {}
            for name in metrics:
                candidate = output.get(name)
                if finite_number(candidate):
                    values[name] = candidate
                else:
                    issues.append("INVALID_OR_MISSING_METRIC:" + name)
            for name in tags:
                candidate = arguments.get(name)
                if scalar(candidate):
                    collected[name] = candidate
                else:
                    issues.append("INVALID_TAG:" + name)
        except Exception:  # noqa: BLE001 - telemetry failures must preserve business outcomes
            issues.append("EXTRACTION_FAILED")
        for name in comparison_keys:
            if name not in collected or collected[name] is None:
                issues.append("MISSING_COMPARISON:" + name)
        for name, descriptor in metrics.items():
            if descriptor.baseline and descriptor.unit != metrics[descriptor.baseline].unit:
                issues.append("BASELINE_UNIT_MISMATCH:" + name)
        if issues:
            self._diagnose("INVALID_RESULT")
        return {
            "call_id": str(uuid4()),
            "values": values,
            "metrics": descriptors,
            "tags": collected,
            "comparison_keys": list(comparison_keys),
            "valid": not issues,
            "issues": issues,
        }

    def _update_receipts(self):
        self._expire_watermarks()
        ids = set(self._ids)
        for mark in self._watermarks:
            ids.update(mark.ids)
        if not ids:
            states = {}
        elif not self._box:
            return
        else:
            states = self._box.statuses(ids, deadline=time.monotonic() + 0.05)
        failures = {
            key
            for key, value in states.items()
            if value in ("dropped", "quarantined", "superseded")
        }
        self._terminal_failure |= bool(failures & self._ids)
        self._ids.difference_update(key for key, value in states.items() if value != "pending")
        for mark in self._watermarks:
            if time.monotonic() >= mark.deadline:
                mark.event.set()
                continue
            mark.failed |= bool(failures & mark.ids)
            if mark.failed:
                mark.event.set()
            elif not mark.batches and all(states.get(key) == "ack" for key in mark.ids):
                mark.success = True
                mark.event.set()

    def _run(self):
        next_send = time.monotonic()
        try:
            while True:
                self._wake.wait(timeout=min(self.checkpoint_interval, 0.1))
                self._wake.clear()
                if self._closed:
                    while True:
                        with self._lock:
                            saved = self._checkpoint(deadline=time.monotonic() + 0.05, force=True)
                            remaining = bool(self._deltas or self._results or self._batches)
                        if not saved or not remaining or time.monotonic() >= self._close_deadline:
                            break
                    break
                if not self._active():
                    continue
                try:
                    with self._lock:
                        if (
                            self._batches
                            or self._watermarks
                            or time.monotonic() - self._last_checkpoint >= self.checkpoint_interval
                        ):
                            self._checkpoint(
                                deadline=time.monotonic() + 0.05, force=bool(self._watermarks)
                            )
                        send = self._force_send or time.monotonic() >= next_send
                        self._force_send = False
                        sender = self._sender
                        self._update_receipts()
                    if sender and send and not self._stop.is_set():
                        sender.cycle(self._stop, budget=self.request_timeout)
                        next_send = time.monotonic() + self.send_interval
                        if (
                            not self._stop.is_set()
                            and time.monotonic() - self._last_health >= self.send_interval
                        ):
                            self._box.health(
                                self._base, self.endpoint, deadline=time.monotonic() + 0.05
                            )
                            self._last_health = time.monotonic()
                            sender.cycle(self._stop, budget=self.request_timeout)
                    with self._lock:
                        self._update_receipts()
                except Exception:  # noqa: BLE001 - background faults are retryable diagnostics
                    self._diagnose("BACKGROUND_FAILED")
        finally:
            if self._box and self._sender:
                try:
                    self._box.release(self._sender.owner, deadline=time.monotonic() + 0.05)
                except Exception:  # noqa: BLE001 - persisted leases expire after a bounded interval
                    self._diagnose("LEASE_RELEASE_FAILED")

    def flush(self, timeout=3.0) -> bool:
        if not finite_number(timeout) or timeout < 0:
            raise ValueError("timeout must be finite and nonnegative")
        deadline = time.monotonic() + timeout
        active = self._active()
        if not self._lock.acquire(timeout=max(0, deadline - time.monotonic())):
            return False
        try:
            if not self._activated:
                return True
            if not active:
                return not (
                    self._ids
                    or self._batches
                    or self._deltas
                    or self._results
                    or self._terminal_failure
                    or self._memory_drops
                )
            self._seal()
            mark = _Watermark(
                {batch.sequence for batch in self._batches},
                set(self._ids),
                deadline,
                failed=self._terminal_failure or bool(self._memory_drops),
            )
            self._watermarks.append(mark)
            self._force_send = True
            self._start_worker()
            self._wake.set()
        finally:
            self._lock.release()
        mark.event.wait(timeout=max(0, deadline - time.monotonic()))
        return mark.event.is_set() and mark.success

    def close(self, timeout=3.0) -> bool:
        if not finite_number(timeout) or timeout < 0:
            raise ValueError("timeout must be finite and nonnegative")
        deadline = time.monotonic() + timeout
        if self._pid != os.getpid():
            self._reset_process()
        # Stop requests before waiting on a lock held by checkpoint/network teardown.
        self._closed = True
        self._close_deadline = max(self._close_deadline, deadline)
        self._stop.set()
        self._wake.set()
        if not self._lock.acquire(timeout=max(0, deadline - time.monotonic())):
            return False
        try:
            if self._activated and (self._deltas or self._results or self._batches):
                self._start_worker()
            thread = self._thread
        finally:
            self._lock.release()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0, deadline - time.monotonic()))
        return thread is None or not thread.is_alive()

    def status(self) -> dict:
        self._active()
        with self._lock:
            result = {
                "enabled": self._active(),
                "closed": self._closed,
                "diagnostics": {code: item[1] for code, item in self._diagnostics.items()},
                "pending_memory_bytes": self._pending_bytes,
                "memory_dropped_records": self._memory_drops,
            }
            if self._box:
                try:
                    result.update(self._box.status(self._box.namespace(self._base)))
                except Exception:  # noqa: BLE001 - diagnostics preserve business outcomes
                    result["last_error_code"] = "STATE_UNAVAILABLE"
            return result
