"""Disabled source bindings and persisted queues make zero real HTTP requests."""

import json
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from seal.runtime.maintenance import queue_status


@contextmanager
def receiver():
    seen = []
    status = [503]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(status[0])
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1/traces", seen, status
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def run(arguments, cwd, env):
    return subprocess.run(
        [sys.executable, *arguments],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def test_off_prevents_old_queue_replay_and_new_calls_in_fresh_process(tmp_path):
    script = """
import os, sys
from seal import Client
c = Client(project='disabled', stack='disabled', version='1', build_id='1',
           endpoint=sys.argv[1], state_dir=sys.argv[2], request_timeout=.05)
fn = c.track('step')(lambda: 12)
assert fn() == 12
confirmed = c.flush(.2)
if os.environ.get('SEAL_TELEMETRY') != 'off':
    assert not confirmed
c.close(.2)
"""
    state = tmp_path / "state"
    env = os.environ.copy()
    env.pop("SEAL_TELEMETRY", None)
    with receiver() as (endpoint, seen, status):
        first = run(["-c", script, endpoint, str(state)], tmp_path, env)
        assert first.returncode == 0, first.stderr
        before = queue_status(state)["pending_records"]
        assert before > 0 and seen
        seen.clear()
        status[0] = 200
        env["SEAL_TELEMETRY"] = "off"
        disabled = run(["-c", script, endpoint, str(state)], tmp_path, env)
        assert disabled.returncode == 0, disabled.stderr
        cli = run(
            ["-m", "seal", "telemetry", "flush", "--state-dir", str(state), "--timeout", "1"],
            tmp_path,
            env,
        )
        assert cli.returncode != 0
        assert seen == []
        assert queue_status(state)["pending_records"] == before


def test_generated_development_binding_never_sends_even_when_called(tmp_path):
    project = tmp_path / "project"
    package = project / "src" / "source_algo"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (project / "pyproject.toml").write_text(
        '[build-system]\nrequires=["setuptools>=75"]\nbuild-backend="setuptools.build_meta"\n'
        '[project]\nname="source-algo"\nversion="1.0"\n',
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.pop("SEAL_TELEMETRY", None)
    initialized = run(
        ["-m", "seal", "init", str(project), "--package", "source_algo"], tmp_path, env
    )
    assert initialized.returncode == 0, initialized.stderr
    config_path = package / "_seal_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    assert config["enabled"] is False
    with receiver() as (endpoint, seen, status):
        status[0] = 200
        # Route this disabled fixture to a real observer without changing enablement.
        config["endpoint"] = endpoint
        config_path.write_text(json.dumps(config), encoding="utf-8")
        state = tmp_path / "unused-state"
        env["PYTHONPATH"] = str(project / "src")
        env["SEAL_STATE_DIR"] = str(state)
        result = run(
            ["-c", "from source_algo._seal import track; assert track('run')(lambda: 42)() == 42"],
            tmp_path,
            env,
        )
        assert result.returncode == 0, result.stderr
        assert not seen
        assert not state.exists()
