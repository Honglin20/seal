"""Process identity shared across projects, renewed after fork."""

import os
import threading
from uuid import uuid4

_pid = None
_session = None
_lock = threading.Lock()


def _after_fork():
    global _pid, _session, _lock
    _pid = None
    _session = None
    _lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def process_session() -> str:
    global _pid, _session
    with _lock:
        if _pid != os.getpid():
            _pid, _session = os.getpid(), str(uuid4())
        return _session
