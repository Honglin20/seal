"""Official OTel transport with an explicit durable-receiver acknowledgement boundary."""

from __future__ import annotations

import time
from dataclasses import dataclass
from secrets import randbits

import requests
from opentelemetry.exporter.otlp.proto.http import Compression
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.trace import SpanContext, TraceFlags

from seal.records import MAX_BATCH_BYTES, canonical_json


@dataclass(frozen=True)
class SendResult:
    acknowledged: bool
    status: int | None
    code: str


class _ExplicitAuth(requests.auth.AuthBase):
    """Do not consult host netrc; the ingest token is set at the send boundary."""

    def __call__(self, request):
        return request


class _SealSession(requests.Session):
    """Isolate host OTel headers and mTLS at requests' public send boundary."""

    def __init__(self, token):
        super().__init__()
        self._ingest_token = token
        self.auth = _ExplicitAuth()

    def send(self, request, **kwargs):
        content_length = request.headers.get("Content-Length")
        request.headers.clear()
        request.headers.update(
            {
                "Content-Type": "application/x-protobuf",
                "User-Agent": "seal-toolkit/0.1.0",
                "Accept-Encoding": "identity",
            }
        )
        if content_length is not None:
            request.headers["Content-Length"] = content_length
        if self._ingest_token:
            request.headers["Authorization"] = f"Bearer {self._ingest_token}"
        # OTel merges its environment settings even with an explicit session.
        # Keep ordinary requests CA/proxy settings, not host OTel mTLS/CA paths.
        settings = self.merge_environment_settings(request.url, {}, False, None, None)
        kwargs["cert"] = None
        kwargs["verify"] = settings["verify"]
        # A SEAL ACK belongs to this configured receiver. Never forward records
        # or reattach its credential to a redirect target.
        kwargs["allow_redirects"] = False
        return super().send(request, **kwargs)


def send_records(
    endpoint: str, records: list[dict], *, timeout: float = 3.0, token: str | None = None
) -> SendResult:
    """The receiver must implement SEAL's atomic commit-before-ACK contract."""
    observed = {"status": None, "ack": False, "code": "NETWORK"}
    session = _SealSession(token)

    def response_hook(response, *args, **kwargs):
        observed.update(status=response.status_code, ack=False, code="HTTP_ERROR")
        if response.status_code != 200:
            return
        if (
            response.headers.get("Content-Type", "").split(";")[0].strip()
            != "application/x-protobuf"
        ):
            observed["code"] = "INVALID_ACK"
            return
        try:
            reply = ExportTraceServiceResponse.FromString(response.content)
            if reply.HasField("partial_success"):
                observed["code"] = "PARTIAL_SUCCESS"
                return
        except Exception:  # noqa: BLE001 - transport failure must preserve durable records
            observed["code"] = "INVALID_ACK"
            return
        observed.update(ack=True, code="OK")

    session.hooks["response"].append(response_hook)
    exporter = None
    try:
        exporter = OTLPSpanExporter(
            endpoint=endpoint,
            session=session,
            timeout=max(0.001, timeout),
            headers={"Authorization": f"Bearer {token}"} if token else {},
            compression=Compression.NoCompression,
            max_request_size=MAX_BATCH_BYTES,
        )
        now = time.time_ns()
        spans = [
            ReadableSpan(
                name="seal." + record["kind"],
                context=SpanContext(randbits(128) or 1, randbits(64) or 1, False, TraceFlags(1)),
                resource=Resource({"service.name": "seal"}),
                attributes={"seal.schema_version": 1, "seal.record": canonical_json(record)},
                start_time=now,
                end_time=now + 1,
            )
            for record in records
        ]
        result = exporter.export(spans)
        accepted = result is SpanExportResult.SUCCESS and observed["ack"]
        return SendResult(accepted, observed["status"], "OK" if accepted else observed["code"])
    except Exception:  # noqa: BLE001 - transport failure must preserve durable records
        return SendResult(False, observed["status"], "TRANSPORT_ERROR")
    finally:
        if exporter is not None:
            exporter.shutdown()
        session.close()
