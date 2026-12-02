"""Verify request deadlines through the pinned provider SDKs with local HTTP."""

from __future__ import annotations

import gzip
import io
import json
import socket
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from stt_app.transcriber import assemblyai_provider, groq_provider
from stt_app.transcriber._sdk_http_deadline import SDKDeadlineTransport
from stt_app.transcriber.base import TranscriptionError

_SDK_REQUEST_TIMEOUT = 1.2
_SLOW_BYTES = 100


@pytest.fixture
def sdk_service(monkeypatch):
    seen = []

    class Service(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.command, self.path, self.headers, body))
            if self.path == "/v2/upload":
                self.reply({"upload_url": f"{url}/uploaded.wav"})
            elif self.path == "/v2/transcript":
                self.reply(
                    {
                        "id": "local-job-id",
                        "status": "queued",
                        "audio_url": f"{url}/uploaded.wav",
                    }
                )
            elif self.path == "/openai/v1/audio/transcriptions":
                self.reply(b"transcribed speech", slow=True)
            else:
                self.send_error(404)

        def do_GET(self):
            seen.append((self.command, self.path, self.headers, b""))
            if self.path == "http://sdk-service.invalid/error":
                body = gzip.compress(b'{"message":"Rate limited"}')
                self.send_response(429)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/v2/transcript/local-job-id":
                self.reply(
                    {
                        "id": "local-job-id",
                        "status": "completed",
                        "audio_url": f"{url}/uploaded.wav",
                        "text": "transcribed speech",
                    },
                    slow=True,
                )
            else:
                self.send_error(404)

        def reply(self, body, *, slow=False):
            if isinstance(body, dict):
                body = json.dumps(body).encode()
                content_type = "application/json"
                if slow:
                    body = b" " * _SLOW_BYTES + body
            else:
                content_type = "text/plain"
                if slow:
                    body += b" " * _SLOW_BYTES
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                if slow:
                    for byte in body[:_SLOW_BYTES]:
                        self.wfile.write(bytes([byte]))
                        time.sleep(0.035)
                    self.wfile.write(body[_SLOW_BYTES:])
                else:
                    self.wfile.write(body)
            except OSError:
                pass  # The client closes its connection at the deadline.

        def log_message(self, *_args):
            pass

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with ThreadingHTTPServer(("127.0.0.1", 0), Service) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield url, seen
        finally:
            server.shutdown()
            thread.join(timeout=2)


@pytest.fixture
def audio():
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(16000)
        target.writeframes(b"\x00\x01" * 16000)
    return buffer.getvalue()


def test_groq_stops_a_slow_reply_without_repeating_the_upload(sdk_service, audio):
    from groq import Groq

    url, seen = sdk_service

    def local_client(**kwargs):
        kwargs["base_url"] = url
        kwargs["timeout"] = httpx.Timeout(_SDK_REQUEST_TIMEOUT)
        return Groq(**kwargs)

    transcriber = groq_provider.GroqTranscriber(
        api_key="local-test-key", groq_client_class=local_client
    )
    try:
        with pytest.raises(TranscriptionError, match="timed out"):
            transcriber.transcribe_batch(audio)
    finally:
        transcriber.close()
    assert [item[:2] for item in seen] == [("POST", "/openai/v1/audio/transcriptions")]
    assert seen[0][2]["Authorization"] == "Bearer local-test-key"
    assert audio in seen[0][3]


def test_assemblyai_times_out_a_slow_poll_with_the_job_id(
    sdk_service, audio, monkeypatch
):
    import assemblyai

    url, seen = sdk_service
    monkeypatch.setitem(assemblyai_provider.ASSEMBLYAI_API_BASE_URLS, "auto", url)
    monkeypatch.setattr(assemblyai.settings, "http_timeout", _SDK_REQUEST_TIMEOUT)
    monkeypatch.setattr(assemblyai.settings, "polling_interval", 0.5)

    with pytest.raises(
        TranscriptionError, match=r"timed out.*local-job-id|local-job-id.*timed out"
    ):
        assemblyai_provider.AssemblyAITranscriber(
            api_key="local-test-key"
        ).transcribe_batch(audio)

    assert [item[:2] for item in seen] == [
        ("POST", "/v2/upload"),
        ("POST", "/v2/transcript"),
        *[("GET", "/v2/transcript/local-job-id")] * 3,
    ]
    assert seen[0][2]["Authorization"] == "local-test-key"
    assert seen[0][3] == audio
    assert json.loads(seen[1][3])["audio_url"] == f"{url}/uploaded.wav"


def test_sdk_transport_keeps_proxy_auth_status_and_encoded_response(
    sdk_service, monkeypatch
):
    url, seen = sdk_service
    proxy = url.replace("://", "://test-user:test-password@")
    monkeypatch.setenv("http_proxy", proxy)
    endpoint = "http://sdk-service.invalid/error"

    def local_only(host, *args, **kwargs):
        assert host == "127.0.0.1"
        return real_resolver(host, *args, **kwargs)

    real_resolver = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", local_only)
    with httpx.Client(
        transport=SDKDeadlineTransport("Example", verify=True, default_timeout=2)
    ) as client:
        response = client.get(endpoint, timeout=2)
    assert response.status_code == 429
    assert response.json() == {"message": "Rate limited"}
    assert response.elapsed.total_seconds() >= 0
    assert [item[:2] for item in seen] == [("GET", endpoint)]
    assert seen[0][2]["Proxy-Authorization"] == "Basic dGVzdC11c2VyOnRlc3QtcGFzc3dvcmQ="


def test_sdk_transport_does_not_wait_for_a_stalled_os_resolver(monkeypatch):
    resolving = threading.Event()
    release = threading.Event()
    stopped = threading.Event()

    def resolve(*_args, **_kwargs):
        resolving.set()
        try:
            release.wait(timeout=2)
            raise socket.gaierror("No address returned in the test.")
        finally:
            stopped.set()

    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    start = time.monotonic()
    try:
        with (
            httpx.Client(
                transport=SDKDeadlineTransport(
                    "Example", verify=True, default_timeout=0.4
                )
            ) as client,
            pytest.raises(httpx.TimeoutException, match="timed out"),
        ):
            client.get("http://sdk-service.invalid", timeout=0.4)
        assert resolving.is_set()
        assert time.monotonic() - start < 1.3
    finally:
        release.set()
    assert stopped.wait(timeout=1)
