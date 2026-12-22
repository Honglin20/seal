"""OTLP/HTTP boundary and the optional, same-origin analysis application."""

from __future__ import annotations

import hmac
import json
import logging
import sqlite3
import zlib
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from google.protobuf.message import DecodeError
from google.rpc.status_pb2 import Status
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from starlette.concurrency import run_in_threadpool

from seal.records import MAX_BATCH_BYTES, MAX_RECORD_BYTES, validate_record

from .admission import IngestAdmission
from .queries import QueryError, export_csv, parse_filters, results, usage
from .store import RecordConflict, Store

log = logging.getLogger(__name__)


class IngestError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _otlp_error(status: int, message: str, *, retry_after: int | None = None) -> Response:
    code = {400: 3, 401: 16, 403: 7, 409: 6, 413: 8, 415: 3, 429: 8, 503: 14}.get(status, 13)
    return Response(
        Status(code=code, message=message).SerializeToString(),
        status_code=status,
        media_type="application/x-protobuf",
        headers={"Retry-After": str(retry_after)} if retry_after is not None else None,
    )


def _json_error(status: int, code: str, message: str, details=None) -> JSONResponse:
    return JSONResponse(
        {
            "error": {"code": code, "message": message, "details": details},
            "request_id": str(uuid4()),
        },
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def _authorized(request: Request, token: str | None) -> bool:
    if token is None:
        return True
    supplied = request.headers.get("authorization", "")
    # Comparing bytes avoids non-ASCII strings raising in compare_digest.
    return hmac.compare_digest(supplied.encode("utf-8"), ("Bearer " + token).encode("utf-8"))


async def _raw_body(request: Request) -> bytes:
    length = request.headers.get("content-length")
    if length is not None:
        try:
            if int(length) < 0:
                raise ValueError()
            if int(length) > MAX_BATCH_BYTES:
                raise IngestError("request exceeds 1 MiB", 413)
        except ValueError as exc:
            if isinstance(exc, IngestError):
                raise
            raise IngestError("invalid content length") from exc
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BATCH_BYTES:
            raise IngestError("request exceeds 1 MiB", 413)
        chunks.append(chunk)
    raw = b"".join(chunks)
    encoding = request.headers.get("content-encoding", "identity").lower()
    if encoding == "gzip":
        try:
            inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
            decoded = inflater.decompress(raw, MAX_BATCH_BYTES + 1)
            if len(decoded) > MAX_BATCH_BYTES or inflater.unconsumed_tail:
                raise IngestError("decoded request exceeds 1 MiB", 413)
            if not inflater.eof or inflater.unused_data:
                raise IngestError("invalid gzip body")
            raw = decoded
        except zlib.error as exc:
            raise IngestError("invalid gzip body") from exc
    elif encoding != "identity":
        raise IngestError("unsupported content encoding", 415)
    return raw


async def _body(request: Request) -> bytes:
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/x-protobuf"
    ):
        raise IngestError("content type must be application/x-protobuf", 415)
    return await _raw_body(request)


async def _json_body(request: Request) -> bytes:
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        raise IngestError("content type must be application/json", 415)
    return await _raw_body(request)


def _json_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(value: str):
    raise ValueError("non-finite JSON value: " + value)


def decode_records(raw: bytes) -> list[dict]:
    """Decode standard OTLP, rejecting an invalid span atomically."""
    try:
        message = ExportTraceServiceRequest.FromString(raw)
        records = []
        for resource in message.resource_spans:
            for scope in resource.scope_spans:
                for span in scope.spans:
                    attributes = {}
                    for attribute in span.attributes:
                        if attribute.key in ("seal.record", "seal.schema_version"):
                            if attribute.key in attributes:
                                raise ValueError("duplicate SEAL span attribute")
                            attributes[attribute.key] = attribute.value
                    if set(attributes) != {"seal.record", "seal.schema_version"}:
                        raise ValueError("span requires seal.record and seal.schema_version")
                    schema = attributes["seal.schema_version"]
                    record_value = attributes["seal.record"]
                    if schema.WhichOneof("value") != "int_value" or schema.int_value != 1:
                        raise ValueError("unsupported span schema version")
                    if record_value.WhichOneof("value") != "string_value":
                        raise ValueError("seal.record must be a JSON string")
                    text = record_value.string_value
                    if len(text.encode("utf-8")) > MAX_RECORD_BYTES:
                        raise ValueError("record exceeds 64 KiB")
                    record = json.loads(
                        text, object_pairs_hook=_json_object, parse_constant=_invalid_constant
                    )
                    records.append(validate_record(record))
        return records
    except (DecodeError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        raise IngestError("invalid OTLP/SEAL batch: " + str(exc)[:256]) from exc


def decode_json_records(raw: bytes) -> list[dict]:
    """Decode a lightweight JSON batch of SEAL records atomically."""
    try:
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_json_object,
            parse_constant=_invalid_constant,
        )
        if not isinstance(payload, dict) or set(payload) != {"records"}:
            raise ValueError("JSON body must be an object with a single 'records' list")
        items = payload["records"]
        if not isinstance(items, list):
            raise TypeError("'records' must be a JSON array")
        return [validate_record(item) for item in items]
    except (UnicodeError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        raise IngestError("invalid JSON/SEAL batch: " + str(exc)[:256]) from exc


def _parameters(request: Request) -> dict[str, str]:
    if len(request.query_params.multi_items()) != len(request.query_params):
        raise QueryError("duplicate query parameters are not allowed")
    return dict(request.query_params)


def create_app(
    database_path: str | Path, *, ingest_token: str | None = None, query_token: str | None = None
) -> FastAPI:
    """Create a configured app; never bind sockets or start background services."""
    for name, token in (("ingest_token", ingest_token), ("query_token", query_token)):
        if token is not None and (not isinstance(token, str) or not token.strip()):
            raise ValueError(f"{name} must be a nonempty string or None")
    app = FastAPI(title="SEAL", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = Store(database_path)
    app.state.ingest_admission = IngestAdmission()

    @app.exception_handler(QueryError)
    async def invalid_query(request: Request, exc: QueryError):
        return _json_error(422, "INVALID_QUERY", str(exc))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return _json_error(422, "INVALID_QUERY", "invalid request")

    @app.exception_handler(sqlite3.Error)
    async def database_error(request: Request, exc: sqlite3.Error):
        log.warning("SEAL database operation failed (%s)", type(exc).__name__)
        return _json_error(503, "DATABASE_UNAVAILABLE", "database temporarily unavailable")

    @app.get("/healthz")
    def healthz():
        with app.state.store.connect() as connection:
            connection.execute("SELECT 1 FROM records LIMIT 1").fetchone()
        return {"status": "ok", "schema_version": 1}

    @app.post("/v1/traces")
    async def ingest(request: Request):
        if not _authorized(request, ingest_token):
            return _otlp_error(401, "invalid ingest credentials")
        admission = app.state.ingest_admission
        decision = admission.acquire()
        if not decision.allowed:
            return _otlp_error(
                429, "ingest capacity exceeded; retry later", retry_after=decision.retry_after
            )
        try:
            records = decode_records(await _body(request))
            await run_in_threadpool(app.state.store.ingest, records)
        except IngestError as exc:
            return _otlp_error(exc.status, str(exc))
        except RecordConflict as exc:
            return _otlp_error(409, str(exc))
        except ValueError as exc:
            return _otlp_error(400, str(exc)[:256])
        except sqlite3.Error as exc:
            log.warning("SEAL ingest database failure (%s)", type(exc).__name__)
            return _otlp_error(503, "database temporarily unavailable")
        finally:
            admission.release()
        return Response(
            ExportTraceServiceResponse().SerializeToString(), media_type="application/x-protobuf"
        )

    @app.post("/v1/records")
    async def ingest_json(request: Request):
        if not _authorized(request, ingest_token):
            return _json_error(401, "UNAUTHORIZED", "invalid ingest credentials")
        admission = app.state.ingest_admission
        decision = admission.acquire()
        if not decision.allowed:
            return JSONResponse(
                {
                    "error": {
                        "code": "RATE_LIMITED",
                        "message": "ingest capacity exceeded; retry later",
                    }
                },
                status_code=429,
                headers={"Retry-After": str(decision.retry_after), "Cache-Control": "no-store"},
            )
        try:
            records = decode_json_records(await _json_body(request))
            await run_in_threadpool(app.state.store.ingest, records)
        except IngestError as exc:
            return _json_error(exc.status, "INVALID_BATCH", str(exc))
        except RecordConflict as exc:
            return _json_error(409, "CONFLICT", str(exc))
        except ValueError as exc:
            return _json_error(400, "INVALID_RECORD", str(exc)[:256])
        except sqlite3.Error as exc:
            log.warning("SEAL ingest database failure (%s)", type(exc).__name__)
            return _json_error(503, "DATABASE_UNAVAILABLE", "database temporarily unavailable")
        finally:
            admission.release()
        return JSONResponse({"accepted": len(records)}, headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/usage")
    def usage_query(request: Request):
        if not _authorized(request, query_token):
            return _json_error(401, "UNAUTHORIZED", "query credentials required")
        return JSONResponse(
            usage(app.state.store, parse_filters(_parameters(request))),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/v1/results")
    def results_query(request: Request):
        if not _authorized(request, query_token):
            return _json_error(401, "UNAUTHORIZED", "query credentials required")
        return JSONResponse(
            results(app.state.store, parse_filters(_parameters(request), results=True)),
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/v1/export")
    def export_query(request: Request):
        if not _authorized(request, query_token):
            return _json_error(401, "UNAUTHORIZED", "query credentials required")
        params = _parameters(request)
        kind = params.get("kind")
        if kind not in ("usage", "results"):
            raise QueryError("kind must be usage or results")
        filters = parse_filters(params, export=True)
        iterator = iter(export_csv(app.state.store, filters, kind))
        # Start the query before sending 200 so database failures remain diagnosable.
        first = next(iterator)

        def stream():
            try:
                yield first
                yield from iterator
            finally:
                iterator.close()

        return StreamingResponse(
            stream(),
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="seal-{kind}.csv"',
                "Cache-Control": "no-store",
            },
        )

    static = Path(__file__).parent / "static"
    app.mount("/assets", StaticFiles(directory=static / "assets", check_dir=False), name="assets")

    @app.get("/")
    def index():
        page = static / "index.html"
        if not page.is_file():
            return _json_error(
                503, "UI_NOT_BUILT", "Web assets are missing; build the frontend distribution"
            )
        return FileResponse(page, media_type="text/html", headers={"Cache-Control": "no-cache"})

    # Vite public assets (for example the application icon) live at the static
    # root. API routes above always take precedence; no arbitrary SPA fallback.
    app.mount("/", StaticFiles(directory=static, check_dir=False), name="frontend")
    return app
