"""Measure a trivial public decorator call; includes real checkpoints and local HTTP."""

from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import requests

from seal import Client


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = args.output.resolve().parent
    root.mkdir(parents=True, exist_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("SEAL_TELEMETRY", None)
    output = (root / "server.log").open("w", encoding="utf-8")
    server = subprocess.Popen(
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
        env=env,
        stdout=output,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    evidence = {"python": sys.version, "platform": platform.platform(), "samples": {}}
    try:
        for _ in range(100):
            try:
                if requests.get(url + "/healthz", timeout=0.1).ok:
                    break
            except requests.RequestException:
                time.sleep(0.05)
        else:
            raise RuntimeError("measurement receiver did not start")
        for mode in ("plain", "disabled", "offline", "online"):
            client = None
            function = lambda: 42
            if mode != "plain":
                client = Client(
                    project="overhead",
                    stack=str(uuid4()),
                    version="1",
                    build_id="measure",
                    endpoint=(url if mode != "offline" else "http://127.0.0.1:1") + "/v1/traces",
                    state_dir=root / mode,
                    enabled=mode != "disabled",
                    request_timeout=0.1,
                )
                function = client.track("trivial")(function)
            try:
                start = time.perf_counter_ns()
                assert function() == 42
                cold_ms = (time.perf_counter_ns() - start) / 1e6
                batches = []
                for _ in range(5):
                    start = time.perf_counter_ns()
                    for _ in range(2000):
                        assert function() == 42
                    batches.append((time.perf_counter_ns() - start) / 2000 / 1000)
                sample = {
                    "first_call_ms": cold_ms,
                    "batch_mean_us_per_call": batches,
                    "median_batch_mean_us": statistics.median(batches),
                    "calls": 10001,
                }
                if client is not None:
                    started = time.monotonic()
                    sample["flush_ack"] = client.flush(5 if mode == "online" else 0.1)
                    sample["flush_seconds"] = time.monotonic() - started
                    sample["status"] = client.status()
                    if mode == "online":
                        response = requests.get(
                            url + "/api/v1/usage", params={"stack": client.stack}, timeout=2
                        )
                        response.raise_for_status()
                        sample["receiver_summary"] = response.json()["summary"]
                        assert sample["flush_ack"] and sample["receiver_summary"]["calls"] == 10001
                    elif mode == "offline":
                        assert not sample["flush_ack"] and sample["status"]["queue_records"] > 0
                    else:
                        assert not (root / mode).exists()
                evidence["samples"][mode] = sample
            finally:
                if client is not None:
                    client.close(1)
        args.output.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        print(
            json.dumps(
                {mode: data["median_batch_mean_us"] for mode, data in evidence["samples"].items()}
            )
        )
    finally:
        server.terminate()
        server.wait(timeout=5)
        output.close()


if __name__ == "__main__":
    main()
