"""Real local reference service for public-interface tests."""

import os
import socket
import subprocess
import sys
import time

import pytest
import requests


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    root = tmp_path_factory.mktemp("receiver")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    output = (root / "server.log").open("w", encoding="utf-8")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "seal",
            "serve",
            "--port",
            str(port),
            "--database",
            str(root / "server.sqlite3"),
        ],
        cwd=root,
        stdout=output,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            if process.poll() is not None:
                pytest.fail((root / "server.log").read_text())
            try:
                if requests.get(url + "/healthz", timeout=0.1).ok:
                    break
            except requests.RequestException:
                time.sleep(0.05)
        else:
            pytest.fail("receiver failed to start")
        yield url
    finally:
        process.terminate()
        process.wait(timeout=5)
        output.close()
