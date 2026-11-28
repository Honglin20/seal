"""Bounded send attempts; business wrappers never perform network requests."""

from __future__ import annotations

import random
import sqlite3
import time
from uuid import uuid4

from seal.runtime.otlp import send_records


class Sender:
    def __init__(self, outbox, endpoint, namespace, *, token=None, request_timeout=3.0):
        self.outbox = outbox
        self.endpoint = endpoint
        self.namespace = namespace
        self.token = token
        self.request_timeout = request_timeout
        self.owner = str(uuid4())
        self.failures = 0
        self.paused_until = 0.0

    def cycle(self, stop, *, budget=3.0):
        if stop.is_set() or time.monotonic() < self.paused_until:
            return
        deadline = time.monotonic() + budget
        try:
            while time.monotonic() < deadline and not stop.is_set():
                if time.monotonic() < self.paused_until:
                    return
                batch = self.outbox.claim(
                    self.endpoint, self.namespace, self.owner, deadline=deadline
                )
                if not batch:
                    return
                self._send(batch, stop, deadline)
        finally:
            # This runs on the sender worker, never the deadline-waiting caller.
            # A short cycle must not strand its own pending rows for a full lease.
            try:
                self.outbox.release(self.owner, deadline=time.monotonic() + 0.05)
            except (TimeoutError, sqlite3.Error):
                pass  # Durable lease expiry remains the crash/locked-database fallback.

    def _send(self, batch, stop, deadline):
        remaining = deadline - time.monotonic()
        ids = [item[0] for item in batch]
        if remaining <= 0 or stop.is_set() or time.monotonic() < self.paused_until:
            if remaining > 0:
                self.outbox.finish(ids, self.owner, status="retry", delay=0, deadline=deadline)
            return
        result = send_records(
            self.endpoint,
            [item[1] for item in batch],
            timeout=min(remaining, self.request_timeout),
            token=self.token,
        )
        if result.acknowledged:
            self.failures = 0
            self.outbox.finish(ids, self.owner, deadline=max(deadline, time.monotonic() + 0.05))
        elif time.monotonic() >= deadline:
            # Socket read timeouts are inactivity limits. A drip-fed response can
            # arrive after our wall-clock budget; leave its lease for recovery.
            return
        elif result.status in (400, 409, 413):
            if len(batch) == 1:
                self.outbox.finish(
                    ids,
                    self.owner,
                    status="quarantined",
                    error="REJECTED_RECORD",
                    deadline=deadline,
                )
            else:
                middle = len(batch) // 2
                self._send(batch[:middle], stop, deadline)
                self._send(batch[middle:], stop, deadline)
        else:
            self.failures = min(10, self.failures + 1)
            delay = min(300.0, 2**self.failures) * random.uniform(0.8, 1.2)
            if result.status in (401, 403):
                delay = 300.0
                self.paused_until = time.monotonic() + delay
            self.outbox.finish(
                ids, self.owner, status="retry", delay=delay, error=result.code, deadline=deadline
            )
