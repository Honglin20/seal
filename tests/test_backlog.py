"""Recover bounded transactions from real persistence outages and large backlogs."""

import time
from uuid import uuid4

import requests

from seal import Client, Metric


def test_large_result_backlog_recovers_through_http(tmp_path, live_server):
    state = tmp_path / "blocked-state"
    state.write_text("temporarily unavailable state directory")
    client = Client(
        project="backlog",
        stack=str(uuid4()),
        version="1",
        build_id="test",
        endpoint=live_server + "/v1/traces",
        state_dir=state,
        checkpoint_interval=0.1,
        send_interval=0.1,
        request_timeout=1,
    )
    metrics = {f"score{index}": Metric(label="量" * 128, unit="值" * 64) for index in range(32)}
    count = 1100

    @client.track("large-results", results=metrics)
    def evaluate(index):
        return {name: index for name in metrics}

    try:
        for index in range(count):
            assert evaluate(index)["score0"] == index
        before = client.status()
        assert 15 * 1024**2 < before["pending_memory_bytes"] < client.max_queue_bytes
        assert before["memory_dropped_records"] == 0
        state.unlink()
        start = time.monotonic()
        confirmed = client.flush(15)
        flush_seconds = time.monotonic() - start
        first_status = client.status()
        # The regression is an unchanging, permanently rolled-back backlog.
        # First require actual persistence progress within the original budget;
        # ACK delivery for 24 MB has no fixed throughput contract.
        assert first_status["pending_memory_bytes"] < before["pending_memory_bytes"], first_status
        first_confirmed = confirmed
        if not confirmed:
            confirmed = client.flush(5)
        usage = requests.get(
            live_server + "/api/v1/usage", params={"stack": client.stack}, timeout=3
        ).json()
        results = requests.get(
            live_server + "/api/v1/results",
            params={"stack": client.stack, "limit": 1},
            timeout=3,
        ).json()
        evidence = {
            "before": before,
            "after": client.status(),
            "http_calls": usage["summary"]["calls"],
            "http_results": results["total"],
            "flush_seconds": flush_seconds,
            "first_confirmed": first_confirmed,
            "first_status": first_status,
            "recovery_seconds": time.monotonic() - start,
        }
        print(evidence)
        assert confirmed, evidence
        assert evidence["after"]["pending_memory_bytes"] == 0
        assert evidence["after"]["memory_dropped_records"] == 0
        assert usage["summary"]["calls"] == count
        assert usage["summary"]["succeeded"] == count
        assert usage["summary"]["processes"] == 1
        assert results["total"] == count
        values = []
        for offset in range(0, count, 200):
            page = requests.get(
                live_server + "/api/v1/results",
                params={"stack": client.stack, "limit": 200, "offset": offset},
                timeout=3,
            ).json()
            values.extend(item["payload"]["values"]["score0"] for item in page["items"])
        assert sorted(values) == list(range(count))
    finally:
        client.close(3)


def test_many_usage_keys_recover_through_http(tmp_path, live_server):
    state = tmp_path / "blocked-state"
    state.write_text("temporarily unavailable state directory")
    client = Client(
        project="many-features",
        stack=str(uuid4()),
        version="1",
        build_id="test",
        endpoint=live_server + "/v1/traces",
        state_dir=state,
        checkpoint_interval=0.1,
        send_interval=0.1,
        request_timeout=1,
    )
    count = 1100
    output = object()
    try:
        for index in range(count):
            feature = f"feature-{index}-" + "x" * 100
            assert client.track(feature)(lambda: output)() is output
        state.unlink()
        start = time.monotonic()
        assert client.flush(15), client.status()
        usage = requests.get(
            live_server + "/api/v1/usage", params={"stack": client.stack}, timeout=3
        ).json()
        print({"usage_keys": count, "recovery_seconds": time.monotonic() - start})
        assert usage["summary"]["calls"] == usage["summary"]["succeeded"] == count
        assert usage["summary"]["processes"] == 1
        assert len(usage["features"]) == count
        assert all(row["calls"] == row["succeeded"] == 1 for row in usage["features"])
    finally:
        client.close(3)
