"""Runtime intent checks through real HTTP, processes, SQLite and public Client API."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
import requests

from seal import Client, Metric
from seal.records import finite_number, timestamp


def make_client(tmp_path, url, **kwargs):
    return Client(
        project=kwargs.pop("project", "runtime"),
        stack=kwargs.pop("stack", str(uuid4())),
        version="0.1.0",
        build_id="test",
        endpoint=url + "/v1/traces",
        state_dir=tmp_path,
        request_timeout=0.5,
        **kwargs,
    )


def usage(url, client):
    response = requests.get(url + "/api/v1/usage", params={"stack": client.stack}, timeout=3)
    response.raise_for_status()
    return response.json()


def test_10000_threaded_calls_one_process_and_multiple_clients(tmp_path, live_server):
    first = make_client(tmp_path, live_server)
    second = make_client(tmp_path, live_server, stack=first.stack, project="another-library")
    returned = object()
    function = first.track("optimizer.step")(lambda: returned)
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            assert all(pool.map(lambda _: function() is returned, range(10000)))
        assert first.flush(timeout=10), first.status()
        first_counts = usage(live_server, first)
        assert first_counts["summary"]["calls"] == 10000
        assert first_counts["summary"]["processes"] == 1
        assert first_counts["summary"]["succeeded"] == 10000
        second.track("search")(lambda: 4)()
        assert first.close(timeout=1)
        second.track("search")(lambda: 4)()
        assert second.flush(timeout=10), second.status()
        summary = usage(live_server, second)["summary"]
        assert summary["calls"] == 10002
        assert summary["processes"] == 1
        assert summary["deployments"] == 1
    finally:
        first.close()
        second.close()


def test_original_exception_result_identity_and_extraction(tmp_path, live_server):
    client = make_client(tmp_path, live_server)
    original = RuntimeError("private exception text must not be collected")
    output = {"before": 2.0, "after": 1.0, "private": object()}

    @client.track(
        "evaluate",
        results={
            "before": Metric(unit="loss", direction="min"),
            "after": Metric(unit="loss", direction="min", baseline="before"),
        },
        tags=("seed",),
        comparison_keys=("seed",),
    )
    def evaluate(seed=7):
        return output

    @client.track("failure")
    def failure():
        raise original

    @client.track("bad-extractor", results=("value",), extractor=lambda _: 1 / 0)
    def extracted():
        return output

    try:
        assert evaluate() is output
        assert extracted() is output
        with pytest.raises(RuntimeError) as caught:
            failure()
        assert caught.value is original
        assert any(frame.name == "failure" for frame in caught.traceback)
        assert client.flush(timeout=10), client.status()
        summary = usage(live_server, client)["summary"]
        assert (summary["calls"], summary["succeeded"], summary["failed"]) == (3, 2, 1)
        response = requests.get(
            live_server + "/api/v1/results", params={"stack": client.stack}, timeout=3
        ).json()
        assert response["total"] == 2
        items = {item["feature_id"]: item["payload"] for item in response["items"]}
        assert items["evaluate"]["tags"] == {"seed": 7}
        assert items["evaluate"]["values"] == {"before": 2, "after": 1}
        assert items["evaluate"]["valid"]
        assert not items["bad-extractor"]["valid"]
        assert "private exception text" not in json.dumps(response)
    finally:
        client.close()


def test_real_second_process_counting(tmp_path, live_server):
    stack = str(uuid4())
    script = """
import json,sys
from seal import Client
state,stack,endpoint,count = sys.argv[1:]
client=Client(project='subprocess',stack=stack,version='1',build_id='test',
              endpoint=endpoint,state_dir=state,request_timeout=.2)
@client.track('run')
def run(): return 1
for _ in range(int(count)): run()
assert client.flush(timeout=10)
assert client.close(timeout=1)
"""
    for count in (5, 7):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                script,
                str(tmp_path),
                stack,
                live_server + "/v1/traces",
                str(count),
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert result.returncode == 0, result.stderr
    payload = requests.get(live_server + "/api/v1/usage", params={"stack": stack}, timeout=3).json()
    assert payload["summary"]["calls"] == 12
    assert payload["summary"]["processes"] == 2
    assert payload["summary"]["deployments"] == 1


def test_periodic_checkpoint_without_flush(tmp_path, live_server):
    client = make_client(tmp_path, live_server, checkpoint_interval=0.1, send_interval=0.1)
    function = client.track("tick")(lambda: None)
    try:
        for _ in range(13):
            function()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if usage(live_server, client)["summary"]["succeeded"] == 13:
                break
            time.sleep(0.05)
        else:
            pytest.fail(str(client.status()))
    finally:
        client.close()


def test_unwritable_state_and_locked_db_do_not_change_business(tmp_path, live_server):
    invalid = tmp_path / "not-a-directory"
    invalid.write_text("file")
    broken = make_client(invalid, live_server)
    item = object()
    try:
        assert broken.track("run")(lambda: item)() is item
        assert not broken.flush(timeout=0.1)
        assert broken.status()["diagnostics"]["STATE_UNAVAILABLE"] >= 1
    finally:
        broken.close()
    working = make_client(tmp_path / "valid", live_server)
    function = working.track("run")(lambda: item)
    try:
        function()
        assert working.flush(timeout=5)
        db = sqlite3.connect(next((tmp_path / "valid").glob("*/telemetry.sqlite3")))
        db.execute("BEGIN IMMEDIATE")
        start = time.monotonic()
        assert working.track("new-capability")(lambda: item)() is item
        assert time.monotonic() - start < 0.5
        db.rollback()
        db.close()
        assert working.flush(timeout=5), working.status()
        assert usage(live_server, working)["summary"]["calls"] == 2
    finally:
        working.close()


def test_disabled_and_closed_clients_do_not_create_usage(tmp_path, live_server, monkeypatch):
    client = make_client(tmp_path / "off", live_server)
    monkeypatch.setenv("SEAL_TELEMETRY", "off")
    fn = client.track("hidden")(lambda: 12)
    assert fn() == 12
    assert not (tmp_path / "off").exists()
    assert usage(live_server, client)["summary"]["calls"] == 0
    monkeypatch.delenv("SEAL_TELEMETRY")
    assert client.close()
    assert fn() == 12
    assert usage(live_server, client)["summary"]["calls"] == 0


def test_snapshot_completion_uses_start_utc_day(tmp_path, live_server, monkeypatch):
    client = make_client(tmp_path, live_server, send_interval=60)
    moments = iter(["2026-11-27T23:59:59.000000Z", "2026-11-28T00:00:01.000000Z"])
    monkeypatch.setattr("seal.runtime.client.utc_now", lambda: next(moments))
    fn = client.track("long-call")(lambda: 1)
    try:
        fn()
        assert client.flush(timeout=5), client.status()
        result = requests.get(
            live_server + "/api/v1/usage",
            params={"stack": client.stack, "from": "2026-11-27", "to": "2026-11-29"},
            timeout=3,
        ).json()
        assert [r["date"] for r in result["daily"] if r["calls"]] == ["2026-11-27"]
        assert result["summary"]["succeeded"] == 1
    finally:
        client.close()


def test_configuration_errors_fail_before_business(tmp_path, live_server):
    client = make_client(tmp_path, live_server)

    async def asynchronous():
        pass

    def generator():
        yield 1

    with pytest.raises(TypeError):
        client.track("a")(asynchronous)
    with pytest.raises(TypeError):
        client.track("b")(generator)
    with pytest.raises(ValueError):
        client.track("c", tags=("missing",))(lambda: 1)
    with pytest.raises(ValueError):
        client.track("d", results={"loss": Metric(baseline="unknown")})
    client.close()


def test_extreme_numbers_are_invalid_without_exception():
    assert not finite_number(10**10000)
    assert not finite_number(float("inf"))
    with pytest.raises(ValueError):
        timestamp("2026-W48-6T12:00:00Z")
