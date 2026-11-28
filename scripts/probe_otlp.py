"""P0: exercise official exporter over a real local HTTP socket."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)

from seal.records import utc_now, validate_record
from seal.runtime.otlp import send_records


def main():
    received = []
    mode = ["ack"]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = ExportTraceServiceRequest.FromString(
                self.rfile.read(int(self.headers["Content-Length"]))
            )
            for resource in request.resource_spans:
                for scope in resource.scope_spans:
                    for span in scope.spans:
                        record = json.loads(
                            next(
                                a.value.string_value
                                for a in span.attributes
                                if a.key == "seal.record"
                            )
                        )
                        received.append(validate_record(record))
            reply = ExportTraceServiceResponse()
            if mode[0] == "partial":
                reply.partial_success.rejected_spans = 1
            self.send_response(401 if mode[0] == "unauthorized" else 200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.end_headers()
            self.wfile.write(reply.SerializeToString())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stamp = utc_now()
    record = {
        "schema_version": 1,
        "record_id": str(uuid4()),
        "kind": "usage_snapshot",
        "occurred_at": stamp,
        "stack_id": "probe",
        "project_id": "probe",
        "version": "0.1.0",
        "build_id": "probe",
        "install_id": str(uuid4()),
        "process_session_id": str(uuid4()),
        "feature_id": "probe",
        "payload": {
            "day": stamp[:10],
            "sequence": 1,
            "started": 1,
            "succeeded": 1,
            "failed": 0,
            "duration_ms_sum": 1.0,
            "last_called_at": stamp,
        },
    }
    outcomes = {}
    try:
        for case in ("ack", "partial", "unauthorized"):
            mode[0] = case
            result = send_records(
                f"http://127.0.0.1:{server.server_port}/v1/traces", [record], timeout=1
            )
            outcomes[case] = vars(result)
        assert outcomes["ack"]["acknowledged"]
        assert outcomes["partial"]["code"] == "PARTIAL_SUCCESS"
        assert not outcomes["partial"]["acknowledged"]
        assert outcomes["unauthorized"]["status"] == 401
        assert not outcomes["unauthorized"]["acknowledged"]
        assert received == [record] * 3
        destination = Path(".work/otlp-probe")
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "evidence.json").write_text(json.dumps(outcomes, indent=2), encoding="utf-8")
        print(json.dumps(outcomes, indent=2))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


if __name__ == "__main__":
    main()
