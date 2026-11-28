"""Receiver and public query contracts, using real SQLite transactions and HTTP ASGI."""

from __future__ import annotations

import copy
import csv
import gzip
import io
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from google.rpc.status_pb2 import Status
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)

from seal.records import MAX_BATCH_BYTES, canonical_json
from seal.server import create_app

WINDOW = {"from": "2026-11-20", "to": "2026-11-27"}
INSTALL, SESSION = str(uuid4()), str(uuid4())
DESCRIPTOR = {"label": "Loss", "unit": "loss", "direction": "min", "baseline": None}


def usage_record(*, calls=1, sequence=1, day="2026-11-21", **fields):
    record = {
        "schema_version": 1,
        "record_id": str(uuid4()),
        "kind": "usage_snapshot",
        "occurred_at": day + "T12:00:00Z",
        "stack_id": "research",
        "project_id": "optimizer",
        "version": "1.0",
        "build_id": "build-1",
        "install_id": INSTALL,
        "process_session_id": SESSION,
        "feature_id": "optimize",
        "payload": {
            "day": day,
            "sequence": sequence,
            "started": calls,
            "succeeded": calls,
            "failed": 0,
            "duration_ms_sum": calls * 1.5,
            "last_called_at": day + "T12:00:00Z",
        },
    }
    record.update(fields)
    return record


def evaluation_record(*, value=0.8, seed=1, **fields):
    record = usage_record()
    record.update(
        kind="evaluation_result",
        payload={
            "call_id": str(uuid4()),
            "values": {"loss": value},
            "metrics": {"loss": dict(DESCRIPTOR)},
            "tags": {"seed": seed},
            "comparison_keys": ["seed"],
            "valid": True,
            "issues": [],
        },
    )
    record.update(fields)
    return record


def health_record(*, sequence=1, queue=2, **fields):
    record = usage_record()
    record.update(
        kind="telemetry_health",
        feature_id=None,
        payload={
            "sequence": sequence,
            "queue_records": queue,
            "queue_bytes": queue * 500,
            "dropped_records": 3,
            "quarantined_records": 1,
            "last_error_code": None,
        },
    )
    record.update(fields)
    return record


def otlp(records):
    message = ExportTraceServiceRequest()
    scope = message.resource_spans.add().scope_spans.add()
    for record in records:
        span = scope.spans.add(
            name="seal.record", trace_id=uuid4().bytes, span_id=uuid4().bytes[:8]
        )
        span.attributes.add(key="seal.schema_version").value.int_value = 1
        span.attributes.add(key="seal.record").value.string_value = canonical_json(record)
    return message.SerializeToString()


def post(client, records, **kwargs):
    headers = {"content-type": "application/x-protobuf", **kwargs.pop("headers", {})}
    return client.post("/v1/traces", content=otlp(records), headers=headers, **kwargs)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "server.sqlite3")) as result:
        yield result


def query(client, **params):
    response = client.get("/api/v1/usage", params={**WINDOW, **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_ack_is_protobuf_and_replays_survive_restart(tmp_path):
    path = tmp_path / "server.sqlite3"
    record = usage_record(calls=10_000)
    with TestClient(create_app(path)) as first:
        response = post(first, [record])
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/x-protobuf"
        assert not ExportTraceServiceResponse.FromString(response.content).HasField(
            "partial_success"
        )
    with TestClient(create_app(path)) as second:
        assert post(second, [record]).status_code == 200
        summary = query(second)["summary"]
        assert summary["calls"] == 10_000
        assert summary["processes"] == summary["deployments"] == 1


def test_same_id_different_content_rolls_back_whole_batch(client):
    record = usage_record(calls=10)
    assert post(client, [record]).status_code == 200
    conflict = copy.deepcopy(record)
    conflict["payload"]["started"] = 11
    unrelated = usage_record(feature_id="other")
    response = post(client, [unrelated, conflict])
    assert response.status_code == 409
    assert Status.FromString(response.content).code == 6
    assert query(client)["summary"]["calls"] == 10
    assert len(query(client)["features"]) == 1


def test_sequence_conflicts_and_out_of_order_history(client):
    latest = usage_record(calls=10, sequence=3)
    old = usage_record(calls=5, sequence=1)
    assert post(client, [latest, old]).status_code == 200
    assert query(client)["summary"]["calls"] == 10
    assert post(client, [usage_record(calls=6, sequence=1)]).status_code == 409
    assert post(client, [usage_record(calls=9, sequence=4)]).status_code == 409
    same = copy.deepcopy(latest)
    same["record_id"] = str(uuid4())
    assert post(client, [same]).status_code == 200
    assert query(client)["summary"]["calls"] == 10


def test_database_write_error_never_acknowledges_and_is_atomic(client):
    with sqlite3.connect(client.app.state.store.path) as connection:
        connection.execute(
            "CREATE TRIGGER reject_second BEFORE INSERT ON records "
            "WHEN NEW.feature_id='blocked' BEGIN SELECT RAISE(ABORT,'write failed'); END"
        )
    response = post(client, [usage_record(), usage_record(feature_id="blocked")])
    assert response.status_code == 503
    assert Status.FromString(response.content).code == 14
    assert query(client)["summary"]["calls"] == 0


def test_stack_processes_are_not_added_across_features_and_projects(client):
    other_process = str(uuid4())
    records = [
        usage_record(calls=3),
        usage_record(calls=4, feature_id="calibrate"),
        usage_record(calls=2, project_id="pruning"),
        usage_record(calls=5, process_session_id=other_process),
        usage_record(day="2026-11-15"),
    ]
    assert post(client, records).status_code == 200
    summary = query(client)["summary"]
    assert (summary["calls"], summary["processes"], summary["deployments"]) == (14, 2, 1)
    assert summary["returning_deployments"] == 1
    assert query(client, feature="calibrate")["summary"]["returning_deployments"] == 0
    assert len(query(client)["projects"]) == 2


def test_call_start_day_and_result_completion_day_are_distinct(client):
    call = usage_record(day="2026-11-20", occurred_at="2026-11-21T00:00:01Z")
    result = evaluation_record(occurred_at="2026-11-21T00:00:01Z")
    assert post(client, [call, result]).status_code == 200
    assert query(client, **{"from": "2026-11-20", "to": "2026-11-21"})["summary"]["calls"] == 1
    assert query(client, **{"from": "2026-11-21", "to": "2026-11-22"})["summary"]["calls"] == 0
    response = client.get("/api/v1/results", params={"from": "2026-11-21", "to": "2026-11-22"})
    assert response.json()["total"] == 1


def test_health_latest_is_project_install_scoped_and_does_not_create_usage(client):
    first = health_record()
    latest = health_record(
        sequence=2,
        queue=0,
        process_session_id=str(uuid4()),
        occurred_at="2026-11-22T12:00:00Z",
        version="2.0",
    )
    second_install = health_record(install_id=str(uuid4()), occurred_at="2026-11-20T12:00:00Z")
    assert post(client, [latest, first, second_install]).status_code == 200
    response = query(client, feature="missing", version="missing")
    assert response["summary"]["calls"] == 0
    assert response["health"]["pending_records"] == 2
    assert response["health"]["dropped_records"] == 6
    assert response["health"]["oldest_reported_at"].startswith("2026-11-20T")
    assert response["health"]["newest_reported_at"].startswith("2026-11-22T")
    assert query(client, project="unknown")["health"]["last_received_at"] is None


def test_results_remain_distinct_and_catalog_preserves_schema_and_stack(client):
    records = [
        evaluation_record(seed=1),
        evaluation_record(seed=True),
        evaluation_record(seed="1"),
        evaluation_record(stack_id="another-stack"),
    ]
    different = evaluation_record()
    different["payload"]["metrics"]["loss"]["unit"] = "percent"
    invalid = evaluation_record()
    invalid["payload"].update(values={}, valid=False, issues=["MISSING_METRIC:loss"])
    records += [different, invalid]
    assert post(client, records).status_code == 200
    response = client.get("/api/v1/results", params={**WINDOW, "limit": 2, "offset": 1}).json()
    assert response["total"] == 6 and len(response["items"]) == 2
    assert len(response["metric_catalog"]) == 3
    all_records = client.get("/api/v1/results", params=WINDOW).json()["items"]
    assert {type(item["payload"]["tags"]["seed"]) for item in all_records} == {bool, int, str}
    assert any(
        not item["payload"]["valid"] and item["payload"]["values"] == {} for item in all_records
    )
    assert len({item["record_id"] for item in all_records}) == 6


def test_subsecond_result_sorting_is_chronological(client):
    records = [
        evaluation_record(occurred_at="2026-11-21T12:00:00Z"),
        evaluation_record(occurred_at="2026-11-21T12:00:00.1Z"),
    ]
    assert post(client, records).status_code == 200
    items = client.get("/api/v1/results", params=WINDOW).json()["items"]
    assert items[0]["record_id"] == records[1]["record_id"]


@pytest.mark.parametrize(
    "params",
    [
        {"featre": "x"},
        {"from": "2026-11-20T00:00:00Z"},
        {"from": "2026-11-27", "to": "2026-11-20"},
        {"from": "2020-01-01", "to": "2026-01-01"},
        {"from": "2026-02-30"},
        {"limit": "0"},
        {"limit": "201"},
        {"offset": "-1"},
        {"offset": "1.2"},
        {"limit": "oops"},
    ],
)
def test_invalid_queries_return_structured_422(client, params):
    response = client.get("/api/v1/results", params={**WINDOW, **params})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_QUERY"
    assert response.json()["request_id"]


def test_duplicate_query_and_unrecognized_filter_values(client):
    assert client.get("/api/v1/usage?project=a&project=b").status_code == 422
    assert query(client, project="' OR 1=1 --")["summary"]["calls"] == 0
    assert query(client, feature="unknown")["summary"]["processes"] == 0
    assert query(client)["summary"]["success_rate"] is None
    today = datetime.now(UTC).date()
    response = client.get("/api/v1/usage").json()
    assert response["window"] == {
        "from": (today - timedelta(days=6)).isoformat(),
        "to": (today + timedelta(days=1)).isoformat(),
    }


def test_tokens_separate_ingestion_query_and_export(tmp_path):
    with TestClient(
        create_app(tmp_path / "auth.sqlite3", ingest_token="write", query_token="read")
    ) as client:
        assert post(client, [usage_record()]).status_code == 401
        assert (
            post(client, [usage_record()], headers={"authorization": "Bearer read"}).status_code
            == 401
        )
        assert (
            post(client, [usage_record()], headers={"authorization": "Bearer write"}).status_code
            == 200
        )
        assert client.get("/api/v1/usage").status_code == 401
        assert (
            client.get("/api/v1/usage", headers={"authorization": "Bearer write"}).status_code
            == 401
        )
        assert (
            client.get("/api/v1/usage", headers={"authorization": "Bearer read"}).status_code == 200
        )
        assert client.get("/api/v1/export?kind=usage").status_code == 401
        assert client.get("/healthz").json() == {"status": "ok", "schema_version": 1}


def test_csv_matches_filter_is_complete_and_neutralizes_formula(client):
    records = [evaluation_record(feature_id="=FORMULA()", seed=i) for i in range(3)]
    records.append(evaluation_record(feature_id="other"))
    assert post(client, records).status_code == 200
    response = client.get(
        "/api/v1/export", params={**WINDOW, "kind": "results", "feature": "=FORMULA()"}
    )
    assert response.status_code == 200
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 3
    assert all(row["feature_id"] == "'=FORMULA()" for row in rows)
    assert {json.loads(row["tags"])["seed"] for row in rows} == {0, 1, 2}
    assert client.get("/api/v1/export?kind=unexpected").status_code == 422


def test_malformed_batch_unknown_fields_and_size_bounds_are_atomic(client):
    invalid = usage_record(feature_id="invalid")
    invalid["unexpected"] = "rejected"
    assert post(client, [usage_record(), invalid]).status_code == 400
    assert query(client)["summary"]["calls"] == 0
    headers = {"content-type": "application/x-protobuf"}
    assert client.post("/v1/traces", content=b"\xff", headers=headers).status_code == 400
    assert (
        client.post("/v1/traces", content=b"x" * (MAX_BATCH_BYTES + 1), headers=headers).status_code
        == 413
    )
    assert (
        client.post(
            "/v1/traces", content=b"{}", headers={"content-type": "application/json"}
        ).status_code
        == 415
    )


def test_gzip_decoding_is_bounded(client):
    headers = {"content-type": "application/x-protobuf", "content-encoding": "gzip"}
    response = client.post(
        "/v1/traces", content=gzip.compress(otlp([usage_record()])), headers=headers
    )
    assert response.status_code == 200
    response = client.post(
        "/v1/traces", content=gzip.compress(b"x" * (MAX_BATCH_BYTES + 1)), headers=headers
    )
    assert response.status_code == 413
    assert query(client)["summary"]["calls"] == 1


def test_concurrent_ingests_keep_newest_snapshot_without_duplicate_counts(client):
    # All writers carry cumulative, monotone values; arrival order is arbitrary.
    records = [usage_record(calls=i, sequence=i) for i in range(1, 41)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(lambda record: post(client, [record]).status_code, records))
    assert set(statuses) == {200}
    summary = query(client)["summary"]
    assert summary["calls"] == 40 and summary["processes"] == 1


def test_database_query_and_export_fail_before_success_response(client):
    with sqlite3.connect(client.app.state.store.path) as connection:
        connection.execute("DROP TABLE records")
    for path in ("/api/v1/usage", "/api/v1/results", "/api/v1/export?kind=results", "/healthz"):
        response = client.get(path)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "DATABASE_UNAVAILABLE"


def test_unknown_span_attributes_and_duplicate_json_keys_are_rejected(client):
    message = ExportTraceServiceRequest.FromString(otlp([usage_record()]))
    span = message.resource_spans[0].scope_spans[0].spans[0]
    span.attributes.add(key="seal.schema_version").value.int_value = 1
    headers = {"content-type": "application/x-protobuf"}
    assert (
        client.post("/v1/traces", content=message.SerializeToString(), headers=headers).status_code
        == 400
    )
    message = ExportTraceServiceRequest.FromString(otlp([usage_record()]))
    span = message.resource_spans[0].scope_spans[0].spans[0]
    text = span.attributes[1].value.string_value
    span.attributes[1].value.string_value = '{"schema_version":1,' + text[1:]
    assert (
        client.post("/v1/traces", content=message.SerializeToString(), headers=headers).status_code
        == 400
    )
    assert query(client)["summary"]["calls"] == 0


def test_empty_otlp_request_and_empty_health_never_create_usage(client):
    assert post(client, []).status_code == 200
    response = query(client)
    assert response["summary"]["calls"] == 0
    assert response["summary"]["processes"] == 0
    assert response["health"]["last_received_at"] is None
    assert response["health"]["oldest_reported_at"] is None
