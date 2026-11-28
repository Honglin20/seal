"""Fork inside a tracked function preserves outcomes and process attribution."""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import requests


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires a real POSIX fork")
@pytest.mark.parametrize("mode", ["return", "exception", "nested", "invalid-result"])
def test_fork_during_tracked_call(tmp_path, live_server, mode):
    stack = str(uuid4())
    probe = Path(__file__).parent / "probes" / "fork_inflight.py"
    process = subprocess.Popen(
        [sys.executable, str(probe), live_server + "/v1/traces", str(tmp_path), stack, mode],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=25)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        stdout, stderr = process.communicate()
        pytest.fail(f"fork probe hung: {stdout}\n{stderr}")
    assert process.returncode == 0, stdout + stderr
    report = json.loads(stdout)
    print(stdout.strip())

    usage = requests.get(live_server + "/api/v1/usage", params={"stack": stack}, timeout=3).json()
    assert usage["summary"]["calls"] == 2
    assert usage["summary"]["processes"] == 2
    assert usage["summary"]["deployments"] == 1
    expected_failed = int(mode == "exception")
    assert usage["summary"]["failed"] == expected_failed
    assert usage["summary"]["succeeded"] == 2 - expected_failed
    features = {row["feature_id"]: row for row in usage["features"]}
    assert set(features) == {"inherited-call", "fresh-child"}
    for feature in features.values():
        assert (feature["calls"], feature["processes"]) == (1, 1)

    results = requests.get(
        live_server + "/api/v1/results", params={"stack": stack}, timeout=3
    ).json()
    assert results["total"] == 2 - expected_failed
    for record in results["items"]:
        child = record["feature_id"] == "fresh-child"
        assert (
            record["process_session_id"] == report["child_session" if child else "parent_session"]
        )
        if mode == "invalid-result" and not child:
            assert record["payload"]["values"] == {}
            assert record["payload"]["valid"] is False
            assert "EXTRACTION_FAILED" in record["payload"]["issues"]
        else:
            assert record["payload"]["values"]["score"] == (2 if child else 1)
