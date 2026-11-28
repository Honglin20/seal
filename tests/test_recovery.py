"""Real process death and offline-to-online recovery through the public CLI."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler
from uuid import uuid4

import pytest
import requests
from test_transport import receiver

CHILD = """
import json,sys,time
from pathlib import Path
from seal import Client
state,stack,endpoint,ready,mode=sys.argv[1:]
client=Client(project='recovery',stack=stack,version='1',build_id='recovery',
              endpoint=endpoint,state_dir=state,request_timeout=.1,
              checkpoint_changes=10000,checkpoint_interval=60,send_interval=60)
@client.track('step')
def run(): return 42
if mode=='uncommitted':
    assert run()==42
    assert not client.flush(timeout=.3)
    # Control only checkpoint scheduling: hold the reentrant Client state lock
    # through the remaining public calls and kill barrier. No persistence mock.
    client._lock.acquire()
    for _ in range(499): assert run()==42
else:
    for _ in range(500): assert run()==42
if mode in ('commit','offline'):
    assert not client.flush(timeout=.3)
Path(ready).write_text(json.dumps(client.status()))
if mode=='offline':
    assert client.close(timeout=2)
else:
    while True: time.sleep(1)
"""


def proxy_to(destination):
    class Proxy(BaseHTTPRequestHandler):
        def do_POST(self):
            response = requests.post(
                destination + "/v1/traces",
                data=self.rfile.read(int(self.headers["Content-Length"])),
                headers={"Content-Type": "application/x-protobuf"},
                timeout=3,
            )
            self.send_response(response.status_code)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()
            self.wfile.write(response.content)

        def log_message(self, *args):
            pass

    return Proxy


@pytest.mark.parametrize(
    "mode,expected_calls", [("offline", 500), ("commit", 500), ("uncommitted", 1)]
)
def test_offline_exit_or_kill_then_new_process_flush(tmp_path, live_server, mode, expected_calls):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    stack = str(uuid4())
    state = tmp_path / "state"
    ready = tmp_path / "ready.json"
    log = (tmp_path / "child.log").open("w", encoding="utf-8")
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            CHILD,
            str(state),
            stack,
            f"http://127.0.0.1:{port}/v1/traces",
            str(ready),
            mode,
        ],
        cwd=tmp_path,
        stdout=log,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        for _ in range(200):
            if ready.exists():
                break
            if child.poll() is not None:
                pytest.fail((tmp_path / "child.log").read_text())
            time.sleep(0.02)
        else:
            pytest.fail("child never reached persistence barrier")
        if mode == "offline":
            child.wait(timeout=5)
            assert child.returncode == 0
        else:
            child.kill()
            child.wait(timeout=5)
        database = next(state.glob("*/telemetry.sqlite3"))
        with sqlite3.connect(database) as db:
            before = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT body FROM outbox WHERE status='pending' AND kind='usage_snapshot'"
                )
            ]
            assert before
            original_sessions = {record["process_session_id"] for record in before}
            original_time = {record["occurred_at"] for record in before}
            # Exercise >24h receipt retention without waiting two days in a test.
            if mode == "offline":
                db.execute("UPDATE outbox SET created=created-172800 WHERE status='pending'")
            db.execute(
                "UPDATE outbox SET next_attempt=0,lease_until=0,lease_owner=NULL WHERE status='pending'"
            )
        with receiver(proxy_to(live_server), port=port):
            flushed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "seal",
                    "telemetry",
                    "flush",
                    "--state-dir",
                    str(state),
                    "--timeout",
                    "10",
                ],
                cwd=tmp_path,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert flushed.returncode == 0, flushed.stdout + flushed.stderr
        result = requests.get(
            live_server + "/api/v1/usage", params={"stack": stack}, timeout=3
        ).json()
        assert result["summary"]["calls"] == expected_calls
        assert result["summary"]["processes"] == 1
        with sqlite3.connect(database) as db:
            terminal = db.execute("SELECT COUNT(*) FROM outbox WHERE status='ack'").fetchone()[0]
            assert terminal
        assert len(original_sessions) == 1 and original_time
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        log.close()
