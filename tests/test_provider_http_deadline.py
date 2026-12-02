"""Ordinary slow loopback replies must respect the request budget."""

from __future__ import annotations

import socket
import ssl
import threading
import time
import urllib.error
from urllib.request import Request

import pytest

from stt_app.transcriber._http_utils import open_request, read_http_error_detail
from stt_app.transcriber._socket_deadline import SocketDeadline


@pytest.fixture
def slow_service(monkeypatch):
    client, server = socket.socketpair()
    server.settimeout(2)
    set_socket_option = socket.socket.setsockopt

    def set_option(sock, level, option, *values):
        # The socket pair may use Unix-domain sockets.
        if sock is not client or level != socket.IPPROTO_TCP:
            set_socket_option(sock, level, option, *values)

    def connect(_address, timeout, _source_address):
        client.settimeout(timeout)
        return client

    def send_slowly(data: bytes):
        for byte in data:
            server.sendall(bytes([byte]))
            time.sleep(0.035)

    def respond():
        try:
            request = b""
            while not request.endswith(b"\r\n\r\n"):
                packet = server.recv(4096)
                if not packet:
                    return
                request += packet
            if request.startswith(b"GET /headers "):
                server.sendall(b"HTTP/1.1 200 OK\r\nX-Progress: ")
                send_slowly(b"x" * 45)
                server.sendall(b'\r\nContent-Length: 8\r\n\r\n"speech"')
            else:
                body = b'"speech"'
                status = b"200 OK"
                if request.startswith(b"GET /error "):
                    body = b'{"error": "Slow response."}'
                    status = b"400 Bad Request"
                length = str(len(body) + 45).encode("ascii")
                server.sendall(
                    b"HTTP/1.1 "
                    + status
                    + b"\r\nContent-Length: "
                    + length
                    + b"\r\n\r\n"
                )
                send_slowly(b" " * 45)
                server.sendall(body)
        except OSError:
            pass  # The client closes its connection when its budget expires.
        finally:
            server.close()

    monkeypatch.setenv("NO_PROXY", "test.invalid")
    monkeypatch.setattr(socket.socket, "setsockopt", set_option)
    monkeypatch.setattr(socket, "create_connection", connect)
    thread = threading.Thread(target=respond, daemon=True)
    thread.start()
    try:
        yield "http://test.invalid"
    finally:
        client.close()
        thread.join(timeout=3)


@pytest.mark.parametrize("phase", ["headers", "body"])
def test_slow_response_cannot_exceed_request_timeout(slow_service, phase):
    request = Request(f"{slow_service}/{phase}")
    start = time.monotonic()
    with (
        pytest.raises(TimeoutError, match="timed out"),
        open_request(request, timeout=0.4, provider_name="Example") as response,
    ):
        response.read()
    assert time.monotonic() - start < 1.3


def test_slow_error_body_preserves_status_without_extending_request(slow_service):
    request = Request(f"{slow_service}/error")
    start = time.monotonic()
    with (
        pytest.raises(urllib.error.HTTPError) as error,
        open_request(request, timeout=0.4, provider_name="Example"),
    ):
        pytest.fail("The server answered HTTP 400.")
    assert error.value.code == 400
    assert read_http_error_detail(error.value, redact=str) == ""
    assert time.monotonic() - start < 1.3


def test_slow_connection_setup_returns_without_waiting_for_the_os(monkeypatch):
    release = threading.Event()
    closed = threading.Event()

    class LateConnection:
        def close(self):
            closed.set()

    def connect(_address, _timeout, _source_address):
        release.wait(timeout=1.5)
        return LateConnection()

    monkeypatch.setenv("NO_PROXY", "test.invalid")
    monkeypatch.setattr(socket, "create_connection", connect)
    start = time.monotonic()
    try:
        with pytest.raises(TimeoutError, match="timed out"):
            open_request(
                Request("http://test.invalid"), timeout=0.4, provider_name="Example"
            )
        assert time.monotonic() - start < 1.3
    finally:
        release.set()
    assert closed.wait(timeout=2), "the late connection must be closed before use"


def test_urllib_timeout_is_reported_as_timeout_even_before_the_deadline(monkeypatch):
    def connect(*_args):
        # A Windows timed wait can wake just before the monotonic deadline.
        raise TimeoutError("connection wait ended")

    monkeypatch.setenv("NO_PROXY", "test.invalid")
    monkeypatch.setattr(SocketDeadline, "connect_tcp", connect)
    with pytest.raises(TimeoutError, match="Example request timed out after 5 seconds"):
        open_request(Request("http://test.invalid"), timeout=5, provider_name="Example")


def test_socket_deadline_can_interrupt_an_already_wrapped_tls_connection():
    client, peer = socket.socketpair()
    peer.settimeout(2)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with (
        client,
        peer,
        tls.wrap_socket(
            client, server_hostname="local.test", do_handshake_on_connect=False
        ) as wrapped,
        SocketDeadline(0.1, "TLS request timed out.") as deadline,
    ):
        deadline.track(wrapped)
        assert peer.recv(1) == b""
