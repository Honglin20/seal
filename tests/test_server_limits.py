"""Ingress admission contracts over HTTP/ASGI plus concurrent thread checks."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

import pytest
import requests
import uvicorn
from fastapi.testclient import TestClient
from google.rpc.status_pb2 import Status

from seal.server import create_app
from seal.server.admission import IngestAdmission

HEADERS = {"content-type": "application/x-protobuf"}


class Clock:
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value


def test_ingest_rate_boundary_and_refill_preserve_queries_and_auth(tmp_path):
    clock = Clock()
    app = create_app(tmp_path / "rate.sqlite3", ingest_token="write", query_token="read")
    app.state.ingest_admission = IngestAdmission(clock=clock)
    headers = {**HEADERS, "authorization": "Bearer write"}
    with TestClient(app) as client:
        # An empty standard OTLP request still consumes admission capacity.
        for _ in range(64):
            assert client.post("/v1/traces", content=b"", headers=headers).status_code == 200
        denied = client.post("/v1/traces", content=b"invalid", headers=headers)
        assert denied.status_code == 429
        assert denied.headers["retry-after"] == "1"
        assert denied.headers["content-type"] == "application/x-protobuf"
        assert Status.FromString(denied.content).code == 8
        assert client.post("/v1/traces", content=b"", headers=HEADERS).status_code == 401
        assert (
            client.get("/api/v1/usage", headers={"authorization": "Bearer read"}).status_code == 200
        )
        assert client.get("/healthz").status_code == 200
        clock.value += 0.099
        assert client.post("/v1/traces", content=b"", headers=headers).status_code == 429
        clock.value += 0.002
        assert client.post("/v1/traces", content=b"", headers=headers).status_code == 200
        assert client.post("/v1/traces", content=b"", headers=headers).status_code == 429
        clock.value += 100
        # Idle time refills only to burst, never creates unbounded future credit.
        statuses = [
            client.post("/v1/traces", content=b"", headers=headers).status_code for _ in range(65)
        ]
        assert statuses == [200] * 64 + [429]


async def asgi_request(app, receive, *, headers=None):
    sent = []

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "http",
        "method": "POST",
        "path": "/v1/traces",
        "raw_path": b"/v1/traces",
        "query_string": b"",
        "headers": headers or [(b"content-type", b"application/x-protobuf")],
        "server": ("127.0.0.1", 4318),
        "client": ("127.0.0.1", 12345),
        "root_path": "",
    }
    await app(scope, receive, send)
    status = next(message for message in sent if message["type"] == "http.response.start")
    body = b"".join(
        message.get("body", b"") for message in sent if message["type"] == "http.response.body"
    )
    return status["status"], dict(status["headers"]), body


def test_ninth_concurrent_request_rejected_before_body_and_slots_recover(tmp_path):
    app = create_app(tmp_path / "concurrency.sqlite3")

    async def scenario():
        reached = [asyncio.Event() for _ in range(8)]
        release_body = asyncio.Event()

        async def held_receive(index):
            reached[index].set()
            await release_body.wait()
            return {"type": "http.request", "body": b"", "more_body": False}

        async def forbidden_receive():
            pytest.fail("over-capacity request must be rejected before its body is read")

        tasks = [
            asyncio.create_task(asgi_request(app, lambda index=index: held_receive(index)))
            for index in range(8)
        ]
        try:
            await asyncio.wait_for(asyncio.gather(*(event.wait() for event in reached)), timeout=2)
            # Even a gzip body cannot reach reading/decompression while capacity is full.
            rejected = await asgi_request(
                app,
                forbidden_receive,
                headers=[
                    (b"content-type", b"application/x-protobuf"),
                    (b"content-encoding", b"gzip"),
                ],
            )
            assert rejected[0] == 429 and rejected[1][b"retry-after"] == b"1"
            assert Status.FromString(rejected[2]).code == 8
        finally:
            release_body.set()
        admitted = await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
        assert [response[0] for response in admitted] == [200] * 8

        async def empty_receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        assert (await asgi_request(app, empty_receive))[0] == 200

    asyncio.run(scenario())


def test_cancelled_and_bad_requests_release_concurrent_slots(tmp_path):
    app = create_app(tmp_path / "release.sqlite3")

    async def scenario():
        reached = asyncio.Event()

        async def held_receive():
            reached.set()
            await asyncio.Event().wait()

        # If cancellation leaked a slot, the ninth cancelled request would never
        # reach its body and the event assertion would time out.
        for _ in range(12):
            reached.clear()
            task = asyncio.create_task(asgi_request(app, held_receive))
            await asyncio.wait_for(reached.wait(), timeout=2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(scenario())
    with TestClient(app) as client:
        for _ in range(12):
            assert client.post("/v1/traces", content=b"\xff", headers=HEADERS).status_code == 400
        assert client.post("/v1/traces", content=b"", headers=HEADERS).status_code == 200


def test_rate_and_concurrency_are_atomic_across_threads():
    # Each thread owns a possible request lease, just as separate ASGI event loops do.
    clock = Clock()
    limiter = IngestAdmission(clock=clock)
    acquired = threading.Barrier(17)
    release = threading.Event()

    def attempt():
        decision = limiter.acquire()
        acquired.wait(timeout=5)
        release.wait(timeout=5)
        if decision.allowed:
            limiter.release()
        return decision.allowed

    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = [pool.submit(attempt) for _ in range(16)]
        try:
            acquired.wait(timeout=5)
        finally:
            release.set()
        assert sum(future.result() for future in futures) == 8
    # Eight rejected threads consumed no token. Exactly 56 remain from the burst.
    for _ in range(56):
        assert limiter.acquire().allowed
        limiter.release()
    assert not limiter.acquire().allowed


def test_admission_state_is_per_application_instance(tmp_path):
    first = create_app(tmp_path / "first.sqlite3")
    second = create_app(tmp_path / "second.sqlite3")
    clock = Clock()
    first.state.ingest_admission = IngestAdmission(clock=clock)
    with TestClient(first) as a, TestClient(second) as b:
        for _ in range(64):
            assert a.post("/v1/traces", content=b"", headers=HEADERS).status_code == 200
        assert a.post("/v1/traces", content=b"", headers=HEADERS).status_code == 429
        assert b.post("/v1/traces", content=b"", headers=HEADERS).status_code == 200


@pytest.fixture
def live_receiver(tmp_path):
    """A separate real TCP service; never interacts with the user's running demo."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    address = listener.getsockname()
    server = uvicorn.Server(
        uvicorn.Config(create_app(tmp_path / "tcp.sqlite3"), log_level="error", lifespan="off")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started, "TCP server did not start"
        yield address
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()
        assert not thread.is_alive(), "TCP test server did not stop"


def test_real_http_rate_limit_and_retry_after_recovery(live_receiver):
    host, port = live_receiver
    url = f"http://{host}:{port}/v1/traces"
    accepted = 0
    with requests.Session() as session:
        session.trust_env = False
        for _ in range(256):
            response = session.post(url, data=b"", headers=HEADERS, timeout=2)
            if response.status_code == 429:
                break
            assert response.status_code == 200
            accepted += 1
        else:
            pytest.fail("sustained local HTTP requests did not reach the configured rate limit")
        assert accepted >= 64
        assert Status.FromString(response.content).code == 8
        retry_after = int(response.headers["Retry-After"])
        assert retry_after == 1
        time.sleep(retry_after)
        assert session.post(url, data=b"", headers=HEADERS, timeout=2).status_code == 200


def _headers(connection):
    response = b""
    while b"\r\n\r\n" not in response:
        part = connection.recv(4096)
        assert part, "server closed before response headers"
        response += part
    return response.split(b"\r\n\r\n", 1)[0]


def test_real_http_expect_continue_observes_concurrency_gate(live_receiver):
    host, port = live_receiver
    header = (
        f"POST /v1/traces HTTP/1.1\r\nHost: {host}:{port}\r\n"
        "Content-Type: application/x-protobuf\r\nContent-Length: 1\r\n"
        "Expect: 100-continue\r\n\r\n"
    ).encode("ascii")
    with ExitStack() as stack:
        pending = []
        for _ in range(8):
            connection = stack.enter_context(socket.create_connection(live_receiver, timeout=2))
            connection.sendall(header)
            # Uvicorn emits 100 only when the admitted ASGI handler requests the body.
            assert b"100 Continue" in _headers(connection)
            pending.append(connection)
        refused = stack.enter_context(socket.create_connection(live_receiver, timeout=2))
        refused.sendall(header)
        reply = _headers(refused)
        assert b"429 Too Many Requests" in reply
        assert b"retry-after: 1" in reply.lower()
        assert b"100 Continue" not in reply
        for connection in pending:
            connection.sendall(b"\xff")
            assert b"400 Bad Request" in _headers(connection)
    response = requests.post(
        f"http://{host}:{port}/v1/traces", data=b"", headers=HEADERS, timeout=2
    )
    assert response.status_code == 200
