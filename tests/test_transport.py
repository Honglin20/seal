"""Real HTTP acknowledgement and host-configuration isolation checks."""

from __future__ import annotations

import json
import os
import socket
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
import requests
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse

from seal import Client, Metric
from seal.records import utc_now
from seal.runtime.otlp import send_records


def sample_record():
    stamp = utc_now()
    return {
        "schema_version": 1,
        "record_id": str(uuid4()),
        "kind": "usage_snapshot",
        "occurred_at": stamp,
        "stack_id": str(uuid4()),
        "project_id": "transport",
        "version": "1",
        "build_id": "one",
        "install_id": str(uuid4()),
        "process_session_id": str(uuid4()),
        "feature_id": "call",
        "payload": {
            "day": stamp[:10],
            "sequence": 1,
            "started": 7,
            "succeeded": 7,
            "failed": 0,
            "duration_ms_sum": 3.0,
            "last_called_at": stamp,
        },
    }


@contextmanager
def receiver(handler, port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.parametrize(
    "header_env", ["OTEL_EXPORTER_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_TRACES_HEADERS"]
)
@pytest.mark.parametrize("ingest_token", [None, "explicit-seal-test-token"])
def test_host_otel_credentials_never_leave_process(monkeypatch, header_env, ingest_token):
    captured = []
    monkeypatch.setenv(header_env, "Authorization=Bearer%20host-secret,X-Private=host-only")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_CLIENT_CERTIFICATE", "nonexistent-host-cert.pem")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_CLIENT_KEY", "nonexistent-host-key.pem")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_CERTIFICATE", "nonexistent-host-ca.pem")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_COMPRESSION", "gzip")

    def forbidden_netrc(*args, **kwargs):
        raise AssertionError("SEAL must not consult ambient netrc credentials")

    monkeypatch.setattr("requests.sessions.get_netrc_auth", forbidden_netrc)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            captured.append({k.lower(): v for k, v in self.headers.items()})
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()
            self.wfile.write(ExportTraceServiceResponse().SerializeToString())

        def log_message(self, *args):
            pass

    with receiver(Handler) as url:
        result = send_records(url + "/v1/traces", [sample_record()], token=ingest_token, timeout=1)
    assert result.acknowledged
    assert len(captured) == 1
    assert "host-secret" not in json.dumps(captured)
    assert "host-only" not in json.dumps(captured)
    assert captured[0].get("authorization") == (f"Bearer {ingest_token}" if ingest_token else None)
    assert "content-encoding" not in captured[0]
    assert os.environ[header_env] == "Authorization=Bearer%20host-secret,X-Private=host-only"


def test_commit_then_lost_response_can_be_retried_without_double_count(live_server):
    record = sample_record()
    lose_response = [True]
    committed = []

    class Proxy(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            response = requests.post(
                live_server + "/v1/traces",
                data=body,
                headers={"Content-Type": "application/x-protobuf"},
                timeout=2,
            )
            committed.append(response.status_code)
            if lose_response[0]:
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            self.send_response(response.status_code)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()
            self.wfile.write(response.content)

        def log_message(self, *args):
            pass

    with receiver(Proxy) as url:
        first = send_records(url + "/v1/traces", [record], timeout=0.2)
        assert not first.acknowledged
        assert committed and all(code == 200 for code in committed)
        intermediate = requests.get(
            live_server + "/api/v1/usage", params={"stack": record["stack_id"]}, timeout=2
        ).json()
        assert intermediate["summary"]["calls"] == 7
        lose_response[0] = False
        assert send_records(url + "/v1/traces", [record], timeout=1).acknowledged
    final = requests.get(
        live_server + "/api/v1/usage", params={"stack": record["stack_id"]}, timeout=2
    ).json()
    assert final["summary"]["calls"] == 7
    assert final["summary"]["processes"] == 1


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_never_forwards_records_or_credentials(status):
    received = []
    initial = []

    class Target(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.command, dict(self.headers)))
            self.send_response(200)
            self.end_headers()

        do_GET = do_POST

        def log_message(self, *args):
            pass

    with receiver(Target) as target:

        class Redirect(BaseHTTPRequestHandler):
            def do_POST(self):
                initial.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(status)
                self.send_header("Location", target + "/stolen")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        with receiver(Redirect) as source:
            result = send_records(
                source + "/v1/traces", [sample_record()], token="receiver-only", timeout=1
            )
    assert initial and len(initial) == 1
    assert result.status == status
    assert not result.acknowledged
    assert received == []


def test_json_integer_precision_is_enforced_before_browser_decode(tmp_path, live_server):
    client = Client(
        project="precision",
        stack=str(uuid4()),
        version="1",
        build_id="one",
        state_dir=tmp_path,
        endpoint=live_server + "/v1/traces",
    )

    @client.track(
        "unknown.search",
        results={"score": Metric(unit="score", direction="min")},
        tags=("candidate",),
        comparison_keys=("candidate",),
    )
    def score(candidate):
        return {"score": 0.25}

    try:
        for candidate in (
            9007199254740992,
            9007199254740993,
            "9007199254740992",
            "9007199254740993",
        ):
            assert score(candidate) == {"score": 0.25}
        assert client.flush(5), client.status()
        response = requests.get(
            live_server + "/api/v1/results", params={"stack": client.stack}, timeout=2
        )
        response.raise_for_status()
        items = response.json()["items"]
        assert len(items) == 4
        invalid = [item["payload"] for item in items if not item["payload"]["valid"]]
        assert len(invalid) == 2 and all("candidate" not in item["tags"] for item in invalid)
        strings = {
            item["payload"]["tags"]["candidate"] for item in items if item["payload"]["valid"]
        }
        assert strings == {"9007199254740992", "9007199254740993"}
        assert all("INVALID_TAG:candidate" in item["issues"] for item in invalid)
    finally:
        client.close()
    forged = sample_record()
    forged["payload"]["started"] = 9007199254740993
    assert send_records(live_server + "/v1/traces", [forged], timeout=1).status == 400
