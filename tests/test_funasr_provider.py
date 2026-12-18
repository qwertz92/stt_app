"""Tests for the Alibaba Fun-ASR (DashScope WebSocket) transcription provider."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import socket
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from stt_app.transcriber.base import (
    TranscriptionCanceled,
    TranscriptionError,
    request_transcription_shutdown,
)
from stt_app.transcriber.funasr_provider import (
    DEFAULT_FUNASR_MODEL,
    FunAsrTranscriber,
)


def _wav_bytes(
    pcm: bytes = b"\x00\x00" * 1600, sample_rate: int = 16000, channels: int = 1
) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)
    return buf.getvalue()


def _event(
    event: str,
    sentence_text: str | None = None,
    sentence_end: bool = False,
    error_message: str | None = None,
) -> str:
    header: dict = {"event": event, "task_id": "t"}
    if error_message is not None:
        header["error_message"] = error_message
    payload: dict = {}
    if sentence_text is not None:
        payload = {
            "output": {
                "sentence": {"text": sentence_text, "sentence_end": sentence_end}
            }
        }
    return json.dumps({"header": header, "payload": payload})


def _server_frame(websocket, opcode, data: str) -> bytes:
    response = websocket.ABNF.create_frame(data, opcode)
    response.mask_value = 0  # Frames from the service are unmasked.
    return response.format()


@pytest.fixture
def upgrade_service(monkeypatch):
    """A local WebSocket server that prepares a normal, slowly sent upgrade."""
    import websocket

    requests = []
    tasks = []
    handler_done = threading.Event()

    class Service(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.headers["Authorization"])
            key = self.headers["Sec-WebSocket-Key"]
            accept = base64.b64encode(
                hashlib.sha1(
                    (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii"),
                    usedforsecurity=False,
                ).digest()
            )
            response = (
                b"HTTP/1.1 101 Switching Protocols\r\n"
                b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n"
            )
            self.connection.settimeout(2)
            try:
                # The gaps are shorter than the socket's inactivity timeout.
                for offset in range(0, len(response), 4):
                    self.wfile.write(response[offset : offset + 4])
                    time.sleep(0.035)
                peer = websocket.WebSocket()
                peer.sock = self.connection
                message = peer.recv()
                if not message:
                    return
                tasks.append(json.loads(message))
                self.wfile.write(
                    _server_frame(
                        websocket, websocket.ABNF.OPCODE_TEXT, _event("task-started")
                    )
                )
            except (OSError, websocket.WebSocketException):
                pass  # The client closes its socket when its total budget expires.
            finally:
                handler_done.set()

        def log_message(self, *_args):
            pass

    monkeypatch.setenv("NO_PROXY", "127.0.0.1,funasr-test.invalid")
    monkeypatch.setenv("no_proxy", "127.0.0.1,funasr-test.invalid")
    with ThreadingHTTPServer(("127.0.0.1", 0), Service) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, requests, tasks, handler_done
        finally:
            server.shutdown()
            thread.join(timeout=3)


@pytest.mark.parametrize("quit_during_dns", [False, True])
def test_stalled_open_returns_before_dns_and_sends_no_late_upgrade(
    upgrade_service, monkeypatch, quit_during_dns
):
    import websocket

    from stt_app.transcriber.base import (
        request_transcription_shutdown,
        reset_transcription_shutdown_for_tests,
    )

    port, requests, tasks, _handler_done = upgrade_service
    address = f"ws://funasr-test.invalid:{port}/"
    initial_resolve = socket.getaddrinfo
    initial_create = websocket.create_connection
    resolving = threading.Event()
    release = threading.Event()
    sdk_done = threading.Event()
    app_done = threading.Event()
    results = []

    def resolve(host, port, *args, **kwargs):
        assert host == "funasr-test.invalid"
        resolving.set()
        if not release.wait(3):
            raise RuntimeError("The test did not release its DNS lookup.")
        return initial_resolve("127.0.0.1", port, *args, **kwargs)

    def create(*args, **kwargs):
        try:
            return initial_create(*args, **kwargs)
        finally:
            sdk_done.set()

    def run():
        try:
            results.append(transcriber.test_connection())
        finally:
            app_done.set()

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(websocket, "create_connection", create)
    transcriber = FunAsrTranscriber(api_key="local-test-key", ws_url=address)
    transcriber._request_timeout_s = 2 if quit_during_dns else 0.2
    app_thread = threading.Thread(target=run, daemon=True)
    app_thread.start()
    try:
        assert resolving.wait(2)
        expected = "timed out"
        if quit_during_dns:
            request_transcription_shutdown()
            expected = "shutting down"
        assert app_done.wait(0.75), "the caller is still waiting for the OS resolver"
        assert not sdk_done.is_set()
        [(ok, message)] = results
        assert not ok
        assert expected in message
    finally:
        release.set()
        app_thread.join(timeout=3)
        reset_transcription_shutdown_for_tests()
    assert sdk_done.wait(2)
    assert not app_thread.is_alive()
    assert not requests
    assert not tasks


@pytest.mark.parametrize("budget", [0.25, 2.5])
def test_ordinary_upgrade_uses_one_total_budget_and_only_then_sends_task(
    upgrade_service, budget
):
    port, requests, tasks, handler_done = upgrade_service
    transcriber = FunAsrTranscriber(
        api_key="local-test-key", ws_url=f"ws://127.0.0.1:{port}/"
    )
    transcriber._request_timeout_s = budget

    start = time.monotonic()
    ok, message = transcriber.test_connection()
    elapsed = time.monotonic() - start

    assert handler_done.wait(0.55 if budget < 1 else 2), (
        "the opening socket stayed open"
    )
    assert requests == ["bearer local-test-key"]
    if budget < 1:
        assert not ok
        assert "timed out" in message
        assert not tasks
        assert elapsed < 0.8
    else:
        assert ok, message
        assert [task["header"]["action"] for task in tasks] == ["run-task"]


class FakeWS:
    """A scripted stand-in for a `websocket-client` connection.

    `settimeout` is part of that interface and is what bounds the receive
    loop: the socket timeout has to be pulled in as the total budget runs
    out, because a server PING restarts it and is answered inside
    `recv_data_frame` without ever returning to the caller.
    """

    def __init__(self, events: list[str]):
        self._events = list(events)
        self.sent_text: list[str] = []
        self.sent_binary: list[bytes] = []
        self.timeouts: list[float] = []
        self.closed = False

    def send(self, data):
        self.sent_text.append(data)

    def send_binary(self, data):
        self.sent_binary.append(bytes(data))

    def settimeout(self, seconds):
        self.timeouts.append(seconds)

    def recv(self):
        if not self._events:
            raise AssertionError("recv() called with no more scripted events")
        return self._events.pop(0)

    def close(self):
        self.closed = True

    shutdown = close


def test_slow_websocket_frame_respects_deadline_and_retains_partial_text(monkeypatch):
    import websocket

    from stt_app.transcriber import funasr_provider as provider

    client, server = socket.socketpair()
    server.settimeout(2)
    ws = websocket.WebSocket()
    ws.sock = client
    ws.connected = True

    def frame(event, sentence=None):
        return _server_frame(
            websocket, websocket.ABNF.OPCODE_TEXT, _event(event, sentence)
        )

    def respond():
        with server:
            try:
                server.sendall(frame("task-started"))
                server.sendall(frame("result-generated", "A partial transcript"))
                for byte in frame("task-finished"):
                    server.sendall(bytes([byte]))
                    time.sleep(0.035)
            except OSError:
                pass  # The client closes its connection at the deadline.

    monkeypatch.setattr(provider, "FUNASR_BATCH_MAX_WAIT_S", 0.4)
    monkeypatch.setattr(FunAsrTranscriber, "_connect", lambda *_args: ws)
    thread = threading.Thread(target=respond, daemon=True)
    thread.start()
    start = time.monotonic()
    try:
        with pytest.raises(
            TranscriptionError, match=r"did not finish.*A partial transcript"
        ):
            FunAsrTranscriber(api_key="test-key").transcribe_batch(_wav_bytes())
        assert time.monotonic() - start < 1.3
    finally:
        client.close()
        thread.join(timeout=3)


def test_shutdown_interrupts_a_websocket_receiving_ping_and_keeps_partial(monkeypatch):
    import websocket

    from stt_app.transcriber import funasr_provider as provider
    from stt_app.transcriber.base import (
        request_transcription_shutdown,
        reset_transcription_shutdown_for_tests,
    )

    client, server = socket.socketpair()
    server.settimeout(2)
    ws = websocket.WebSocket()
    ws.sock = client
    ws.connected = True
    peer = websocket.WebSocket()
    peer.sock = server
    ping = _server_frame(websocket, websocket.ABNF.OPCODE_PING, "keepalive")
    quit_at = []

    def respond():
        with server:
            try:
                for event in (
                    _event("task-started"),
                    _event("result-generated", "A partial transcript"),
                ):
                    server.sendall(
                        _server_frame(websocket, websocket.ABNF.OPCODE_TEXT, event)
                    )
                server.sendall(ping)
                while peer.recv_frame().opcode != websocket.ABNF.OPCODE_PONG:
                    pass
                # The PONG proves the client received the partial and is now
                # inside websocket-client's control-frame receive loop.
                quit_at.append(time.monotonic())
                request_transcription_shutdown()
                for _ in range(65):
                    server.sendall(ping)
                    time.sleep(0.03)
            except (OSError, websocket.WebSocketException):
                pass  # The client closes its connection during shutdown.

    monkeypatch.setattr(provider, "FUNASR_BATCH_MAX_WAIT_S", 1.55)
    monkeypatch.setattr(FunAsrTranscriber, "_connect", lambda *_args: ws)
    transcriber = FunAsrTranscriber(api_key="test-key")
    transcriber._request_timeout_s = 0.2
    thread = threading.Thread(target=respond, daemon=True)
    thread.start()
    try:
        with pytest.raises(TranscriptionError) as error:
            transcriber.transcribe_batch(_wav_bytes())
        assert quit_at, "the peer never received the app's PONG"
        assert "The application is shutting down." in str(error.value)
        assert "A partial transcript" in str(error.value)
        assert time.monotonic() - quit_at[0] < 0.7
    finally:
        client.close()
        thread.join(timeout=3)
        reset_transcription_shutdown_for_tests()
    assert not thread.is_alive()


@pytest.mark.parametrize("connection_test", [False, True])
def test_shutdown_skips_the_close_handshake_after_connect(monkeypatch, connection_test):
    import websocket

    from stt_app.transcriber.base import (
        request_transcription_shutdown,
        reset_transcription_shutdown_for_tests,
    )

    client, server = socket.socketpair()
    with client, server:
        ws = websocket.WebSocket()
        ws.sock = client
        ws.connected = True

        def finish_upgrade(*_args):
            request_transcription_shutdown()
            return ws

        monkeypatch.setattr(FunAsrTranscriber, "_connect", finish_upgrade)
        transcriber = FunAsrTranscriber(api_key="test-key")
        try:
            start = time.monotonic()
            if connection_test:
                assert transcriber.test_connection() == (
                    False,
                    "The application is shutting down.",
                )
            else:
                with pytest.raises(TranscriptionError, match="shutting down"):
                    transcriber.transcribe_batch(_wav_bytes())
            assert time.monotonic() - start < 1.5
            assert ws.sock is None
        finally:
            reset_transcription_shutdown_for_tests()


class TestFunAsrInit:
    def test_missing_api_key_raises(self):
        with pytest.raises(TranscriptionError, match="key is missing"):
            FunAsrTranscriber(api_key="")

    def test_default_model(self):
        assert FunAsrTranscriber(api_key="k")._model == DEFAULT_FUNASR_MODEL

    def test_unknown_model_is_kept_and_a_blank_is_the_default(self):
        # An unknown id is one typed in Settings (test_remote_typed_models.py).
        assert FunAsrTranscriber(api_key="k", model="nope")._model == "nope"
        assert FunAsrTranscriber(api_key="k", model=" ")._model == (
            DEFAULT_FUNASR_MODEL
        )

    def test_invalid_language_falls_back_to_auto(self):
        assert FunAsrTranscriber(api_key="k", language_mode="zz")._language_mode == (
            "auto"
        )

    def test_german_is_accepted_as_a_hint(self):
        # The vendor's language_hints list (read 2026-11-24) names `de`.
        assert FunAsrTranscriber(api_key="k", language_mode="de")._language_mode == (
            "de"
        )

    def test_a_code_the_vendor_no_longer_lists_falls_back_to_auto(self):
        assert FunAsrTranscriber(api_key="k", language_mode="yue")._language_mode == (
            "auto"
        )

    def test_supported_language_preserved(self):
        assert FunAsrTranscriber(api_key="k", language_mode="zh")._language_mode == (
            "zh"
        )


class TestFunAsrBatch:
    def test_quit_before_connect_skips_the_upload(self):
        transcriber = FunAsrTranscriber(api_key="synthetic-key")
        transcriber.set_progress_callback(
            lambda _text: request_transcription_shutdown()
        )
        with (
            patch.object(transcriber, "_connect") as connect,
            pytest.raises(TranscriptionCanceled),
        ):
            transcriber.transcribe_batch(_wav_bytes())

        connect.assert_not_called()

    @pytest.mark.parametrize("cancel_during_open", [True, False])
    def test_cancel_before_audio_is_sent(self, cancel_during_open):
        canceled = False

        class CancelingSocket(FakeWS):
            def recv(self):
                nonlocal canceled
                canceled = True
                return super().recv()

        ws = CancelingSocket([_event("task-started")])

        def connect(_timeout):
            nonlocal canceled
            canceled = cancel_during_open
            return ws

        transcriber = FunAsrTranscriber(api_key="synthetic-key")
        transcriber.set_cancel_check(lambda: canceled)
        with (
            patch.object(transcriber, "_connect", side_effect=connect),
            pytest.raises(TranscriptionCanceled),
        ):
            transcriber.transcribe_batch(_wav_bytes())

        assert len(ws.sent_text) == (0 if cancel_during_open else 1)
        assert ws.sent_binary == []
        assert ws.closed

    def test_cancel_during_the_first_frame_stops_the_remaining_audio(self):
        ws = FakeWS([_event("task-started"), _event("task-finished")])
        transcriber = FunAsrTranscriber(api_key="synthetic")
        transcriber.set_cancel_check(lambda: bool(ws.sent_binary))
        with (
            patch.object(transcriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionCanceled),
        ):
            transcriber.transcribe_batch(_wav_bytes(pcm=b"\x01\x00" * 16_000))
        assert len(ws.sent_binary) == 1
        assert len(ws.sent_text) == 1
        assert ws.closed

    def test_transcribe_combines_finalized_sentences(self):
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "Hello", True),
                _event("result-generated", "world", True),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            out = t.transcribe_batch(_wav_bytes())

        assert out == "Hello world"
        run = json.loads(ws.sent_text[0])
        assert run["header"]["action"] == "run-task"
        assert run["payload"]["model"] == DEFAULT_FUNASR_MODEL
        assert run["payload"]["parameters"]["format"] == "pcm"
        assert run["payload"]["parameters"]["sample_rate"] == 16000
        assert run["payload"]["parameters"]["language_hints"] == ["en"]
        finish = json.loads(ws.sent_text[-1])
        assert finish["header"]["action"] == "finish-task"
        assert ws.sent_binary  # audio frames were streamed
        assert ws.closed

    def test_auto_language_omits_hint(self):
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "ok", True),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="auto")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            t.transcribe_batch(_wav_bytes())
        run = json.loads(ws.sent_text[0])
        assert "language_hints" not in run["payload"]["parameters"]

    def test_partial_then_final_sentence(self):
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "Hel", False),
                _event("result-generated", "Hello", True),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            assert t.transcribe_batch(_wav_bytes()) == "Hello"

    def test_unfinished_current_sentence_still_returned(self):
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "partial only", False),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            assert t.transcribe_batch(_wav_bytes()) == "partial only"

    def test_task_failed_raises(self):
        ws = FakeWS([_event("task-failed", error_message="bad request")])
        t = FunAsrTranscriber(api_key="sk")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError, match=r"task failed.*bad request"),
        ):
            t.transcribe_batch(_wav_bytes())

    def test_progress_callback(self):
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "hi", True),
                _event("task-finished"),
            ]
        )
        progress: list[str] = []
        t = FunAsrTranscriber(api_key="sk")
        t.set_progress_callback(progress.append)
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            t.transcribe_batch(_wav_bytes())
        assert progress and "Fun-ASR" in progress[0]

    def test_stereo_input_is_downmixed(self):
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "ok", True),
                _event("task-finished"),
            ]
        )
        stereo = _wav_bytes(pcm=b"\x01\x00\x02\x00" * 800, channels=2)
        t = FunAsrTranscriber(api_key="sk")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            assert t.transcribe_batch(stereo) == "ok"
        # Mono downmix => half the bytes of the stereo frames.
        assert sum(len(b) for b in ws.sent_binary) == 800 * 2

    def test_non_wav_input_raises(self):
        t = FunAsrTranscriber(api_key="sk")
        with pytest.raises(TranscriptionError, match="WAV/PCM"):
            t.transcribe_batch(b"this is not a wav file")


class TestFunAsrConnectionTest:
    def test_connection_success(self):
        ws = FakeWS([_event("task-started")])
        t = FunAsrTranscriber(api_key="k")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            ok, msg = t.test_connection()
        assert ok is True
        assert "valid" in msg.lower()

    def test_connection_auth_failure(self):
        class Boom(Exception):
            status_code = 401

        t = FunAsrTranscriber(api_key="k")
        with patch.object(FunAsrTranscriber, "_connect", side_effect=Boom("401")):
            ok, msg = t.test_connection()
        assert ok is False
        assert "401" in msg


class TestFunAsrFactoryRouting:
    def test_factory_creates_funasr_transcriber(self):
        from stt_app.transcriber.factory import create_transcriber

        class FakeSecretStore:
            def get_api_key(self, provider: str) -> str | None:
                return "test-key" if provider == "funasr" else None

        settings = SimpleNamespace(
            engine="funasr",
            language_mode="zh",
            funasr_model="fun-asr-realtime",
        )
        t = create_transcriber(settings, secret_store=FakeSecretStore())
        assert isinstance(t, FunAsrTranscriber)
        assert t._api_key == "test-key"
        assert t._language_mode == "zh"
        assert t._model == "fun-asr-realtime"


class TestFunAsrStreamEndsEarly:
    """Every exit other than `task-finished` used to lose what had arrived."""

    @staticmethod
    def _two_sentences():
        return [
            _event("task-started"),
            _event("result-generated", sentence_text="Erster Satz.", sentence_end=True),
            _event(
                "result-generated", sentence_text="Zweiter Satz.", sentence_end=True
            ),
        ]

    def _fail(self, tail_events, tail_exception=None):
        events = self._two_sentences() + list(tail_events)

        class _EndingWS(FakeWS):
            def recv(self):
                if self._events:
                    return self._events.pop(0)
                if tail_exception is not None:
                    raise tail_exception
                raise AssertionError("the loop asked for more after the end")

        ws = _EndingWS(events)
        t = FunAsrTranscriber(api_key="sk")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())
        return str(excinfo.value)

    def test_a_server_close_ends_the_loop_instead_of_spinning(self):
        """`recv()` answers "" for a CLOSE frame, not an exception.

        Treating that as "nothing yet, keep waiting" spun the loop until some
        later socket error, so a closed stream was reported as a connection
        fault -- measured at 202 receive calls after the close, still going.
        """
        message = self._fail([""])

        assert "closed the connection" in message, message
        assert "Erster Satz. Zweiter Satz." in message, message

    def test_a_dropped_connection_still_names_what_arrived(self):
        message = self._fail(
            [],
            tail_exception=ConnectionResetError("Connection to remote host was lost"),
        )

        assert "Erster Satz. Zweiter Satz." in message, message

    def test_a_task_failure_still_names_what_arrived(self):
        message = self._fail([_event("task-failed", error_message="bad request")])

        assert "bad request" in message, message
        assert "Erster Satz. Zweiter Satz." in message, message

    def test_a_clean_finish_says_nothing_about_recovered_text(self):
        events = [*self._two_sentences(), _event("task-finished")]
        ws = FakeWS(events)
        t = FunAsrTranscriber(api_key="sk")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            text = t.transcribe_batch(_wav_bytes())

        assert text == "Erster Satz. Zweiter Satz."

    def test_a_failure_with_nothing_received_stays_plain(self):
        ws = FakeWS([_event("task-started"), ""])
        t = FunAsrTranscriber(api_key="sk")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())

        assert "Received before the failure" not in str(excinfo.value)

    def test_the_recovered_text_is_bounded(self):
        long_sentence = "wort " * 900
        events = [
            _event("task-started"),
            _event("result-generated", sentence_text=long_sentence, sentence_end=True),
            "",
        ]
        ws = FakeWS(events)
        t = FunAsrTranscriber(api_key="sk")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())

        message = str(excinfo.value)
        assert len(message) < 2400, len(message)
        assert message.endswith('..."'), message[-40:]


class TestFunAsrTotalBudget:
    """A service that keeps the socket alive without finishing."""

    def test_a_never_finishing_service_gives_the_worker_back(self, monkeypatch):
        """No budget existed: measured at 198 receive calls in 4 s.

        The receive loop holds the app's single `max_workers=1` transcription
        worker, and `ThreadPoolExecutor` joins its started workers from an
        exit handler, so an endless one also stops the process from exiting.
        """
        from stt_app.transcriber import funasr_provider as provider

        monkeypatch.setattr(provider, "FUNASR_BATCH_MAX_WAIT_S", 30.0)
        now = [0.0]
        monkeypatch.setattr(time, "monotonic", lambda: now[0])

        class _PingingWS(FakeWS):
            """Never sends an event; each receive costs a little wall clock."""

            def settimeout(self, seconds):
                super().settimeout(seconds)
                now[0] += max(seconds, 0.001)

            def recv(self):
                return ""  # a keep-alive frame this loop cannot act on

        ws = _PingingWS([_event("task-started")])
        t = FunAsrTranscriber(api_key="sk")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())

        assert now[0] <= 30.0 + 5.0, f"it overran its budget: {now[0]}"
        assert "closed the connection" in str(excinfo.value) or "within" in str(
            excinfo.value
        )

    def test_the_socket_timeout_is_pulled_in_as_the_budget_runs_out(self, monkeypatch):
        """A per-read timeout that a keep-alive restarts cannot bound anything.

        So the remaining budget is handed to the socket: the last read cannot
        outlive the deadline even if frames keep arriving.
        """
        from stt_app.transcriber import funasr_provider as provider

        monkeypatch.setattr(provider, "FUNASR_BATCH_MAX_WAIT_S", 4.0)
        now = [0.0]
        monkeypatch.setattr(time, "monotonic", lambda: now[0])

        ws = FakeWS([_event("task-started"), _event("task-finished")])
        t = FunAsrTranscriber(api_key="sk", request_timeout_s=30)
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            t.transcribe_batch(_wav_bytes())
        first = ws.timeouts[0]

        now[0] = 3.5
        ws2 = FakeWS([_event("task-started"), _event("task-finished")])
        t2 = FunAsrTranscriber(api_key="sk", request_timeout_s=30)
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws2):
            t2.transcribe_batch(_wav_bytes())

        assert first == 4.0, ws.timeouts
        assert ws2.timeouts[0] == 4.0, "the deadline is set at the start of the request"
        assert ws2.timeouts[-1] == 4.0, ws2.timeouts


class TestFunAsrSentenceEnd:
    """An empty final must not throw away the partial that preceded it."""

    def test_an_empty_sentence_end_keeps_the_pending_partial(self):
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "Hallo", False),
                _event("result-generated", "", True),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            out = t.transcribe_batch(_wav_bytes())

        assert out == "Hallo"

    def test_an_empty_sentence_end_mid_stream_keeps_the_order(self):
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "Hallo", False),
                _event("result-generated", "", True),
                _event("result-generated", "Welt.", True),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            out = t.transcribe_batch(_wav_bytes())

        assert out == "Hallo Welt."

    def test_a_final_with_text_replaces_the_partial_it_refines(self):
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "Hallo", False),
                _event("result-generated", "Hallo Welt.", True),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            out = t.transcribe_batch(_wav_bytes())

        assert out == "Hallo Welt."


class TestFunAsrFailureMessage:
    def test_a_vendor_failure_message_is_capped(self):
        """The HTTP providers cap a vendor's error body at 300 characters so it
        cannot fill the overlay; the WebSocket failure message had no cap."""
        from stt_app.transcriber import funasr_provider as provider

        ws = FakeWS([_event("task-failed", error_message="x" * 5000)])
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())
        message = str(excinfo.value)
        assert (
            "Fun-ASR task failed: " + "x" * provider._FAILURE_DETAIL_MAX_CHARS
            in message
        )
        assert "x" * (provider._FAILURE_DETAIL_MAX_CHARS + 1) not in message

    def test_a_nested_error_object_is_unwrapped_not_stringified(self):
        """`str()` of the object hands the user Python dict syntax with the
        request id in it, capped mid-dict -- the shape the HTTP providers
        already refuse. The unwrapping order is shared with
        `read_http_error_detail` (`nested_error_text`), so the two cannot
        drift."""
        ws = FakeWS(
            [
                json.dumps(
                    {
                        "header": {
                            "event": "task-failed",
                            "task_id": "t",
                            "error_message": {
                                "code": "Throttling",
                                "message": "quota exceeded",
                                "request_id": "abc",
                            },
                        },
                    }
                ),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())

        message = str(excinfo.value)
        assert message == "Fun-ASR task failed: quota exceeded"
        assert "{" not in message
        assert "request_id" not in message

    def test_an_error_object_with_no_text_field_is_shown_as_json(self):
        """The last resort is the JSON text, as it is for an HTTP body:
        `str()` would print `{'trace': ['a', 'b']}`, which is Python and not
        what the service sent."""
        ws = FakeWS(
            [
                json.dumps(
                    {
                        "header": {
                            "event": "task-failed",
                            "task_id": "t",
                            "error_message": {"trace": ["a", "b"]},
                        },
                    }
                ),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())

        assert str(excinfo.value) == ('Fun-ASR task failed: {"trace": ["a", "b"]}')

    def test_a_plain_string_error_message_is_unchanged(self):
        ws = FakeWS([_event("task-failed", error_message="bad request")])
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())
        assert str(excinfo.value) == "Fun-ASR task failed: bad request"


class TestFunAsrFieldTypes:
    """`bool("false")` is True and `str(None)` is "None": JSON values are
    checked for their type before they are trusted, as the HTTP error reader
    already does."""

    def test_a_sentence_end_that_is_not_a_boolean_is_not_a_sentence_end(self):
        events = [
            _event("task-started"),
            _event("result-generated", "Hallo", False),
            json.dumps(
                {
                    "header": {"event": "result-generated", "task_id": "t"},
                    "payload": {
                        "output": {"sentence": {"text": "", "sentence_end": "false"}}
                    },
                }
            ),
            _event("result-generated", "Hallo Welt.", True),
            _event("task-finished"),
        ]
        ws = FakeWS(events)
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            # Not "Hallo Hallo Welt.": the string closed no sentence.
            assert t.transcribe_batch(_wav_bytes()) == "Hallo Welt."

    def test_a_null_text_is_no_text(self):
        events = [
            _event("task-started"),
            _event("result-generated", "Hallo", False),
            json.dumps(
                {
                    "header": {"event": "result-generated", "task_id": "t"},
                    "payload": {
                        "output": {"sentence": {"text": None, "sentence_end": True}}
                    },
                }
            ),
            _event("task-finished"),
        ]
        ws = FakeWS(events)
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            # The partial ends the sentence; the literal word "None" does not.
            assert t.transcribe_batch(_wav_bytes()) == "Hallo"


class TestFunAsrHeartbeat:
    """The vendor's server-events page: a `result-generated` whose
    `sentence.heartbeat` is true "is a heartbeat packet and can be ignored"
    (its `sentence_id` is always 0). This provider asks for heartbeats, so
    such packets are expected on a long pause; read as a sentence, one that
    carries `sentence_end` closes the pending partial early and the real
    final is then appended a second time."""

    @staticmethod
    def _sentence(fields: dict) -> str:
        return json.dumps(
            {
                "header": {"event": "result-generated", "task_id": "t"},
                "payload": {"output": {"sentence": fields}},
            }
        )

    @pytest.mark.parametrize(
        "heartbeat_fields",
        [
            {"text": "", "sentence_end": True, "heartbeat": True, "sentence_id": 0},
            {"text": "Hallo Welt.", "sentence_end": True, "heartbeat": True},
            {"text": "", "sentence_end": False, "heartbeat": True},
        ],
        ids=["empty-final", "text-final", "empty-partial"],
    )
    def test_a_heartbeat_packet_does_not_touch_the_transcript(self, heartbeat_fields):
        events = [
            _event("task-started"),
            _event("result-generated", "Hallo", False),
            self._sentence(heartbeat_fields),
            _event("result-generated", "Hallo Welt.", True),
            _event("task-finished"),
        ]
        ws = FakeWS(events)
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            # Not "Hallo Hallo Welt.": the heartbeat closed no sentence.
            assert t.transcribe_batch(_wav_bytes()) == "Hallo Welt."

    def test_only_a_boolean_true_marks_a_heartbeat(self):
        """Typed before trusted, like `sentence_end`: the string "false" is
        not a heartbeat, so that packet is an ordinary partial."""
        events = [
            _event("task-started"),
            _event("result-generated", "Hallo", False),
            self._sentence(
                {"text": "Welt", "sentence_end": False, "heartbeat": "false"}
            ),
            _event("task-finished"),
        ]
        ws = FakeWS(events)
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            assert t.transcribe_batch(_wav_bytes()) == "Welt"

    def test_a_heartbeat_packet_still_resets_the_frame_bound(self):
        """A heartbeat is the server saying it is alive; it must count as an
        event for the unusable-frame bound like any other."""
        from stt_app.transcriber import funasr_provider as provider

        limit = provider._MAX_UNUSABLE_FRAMES
        junk = ["not json"] * (limit - 1)
        events = [
            _event("task-started"),
            _event("result-generated", "Hallo", False),
            *junk,
            self._sentence({"text": "", "sentence_end": False, "heartbeat": True}),
            *junk,
            _event("result-generated", "Hallo Welt.", True),
            _event("task-finished"),
        ]
        ws = FakeWS(events)
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            assert t.transcribe_batch(_wav_bytes()) == "Hallo Welt."


class TestFunAsrUnusableFrames:
    """The receive loop skips frames that are not events; it may not spin on them."""

    def test_junk_frames_before_an_event_are_skipped(self):
        junk = [b"\x00\x01", "not json", "[1, 2]", "42"] * 50
        ws = FakeWS(
            [
                _event("task-started"),
                *junk,
                _event("result-generated", "ok", True),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            assert t.transcribe_batch(_wav_bytes()) == "ok"

    def test_a_flood_of_unusable_frames_fails_instead_of_pinning_a_core(self):
        from stt_app.transcriber import funasr_provider as provider

        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "so far", True),
                *(["not json"] * (provider._MAX_UNUSABLE_FRAMES + 1)),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())

        message = str(excinfo.value)
        assert "frames" in message
        assert "so far" in message, "the text already received was discarded"
        assert ws.closed

    @pytest.mark.parametrize(
        "filler",
        [
            "{}",
            json.dumps({"header": {"event": "ping"}}),
        ],
        ids=["empty-object", "unknown-event"],
    )
    def test_an_object_that_is_not_an_event_does_not_reset_the_bound(self, filler):
        """The count lived inside `_recv_event` and restarted on every JSON
        object it returned; `_collect_transcript` then discarded objects that
        were not transcript events. One `{}` after every thousand junk frames
        therefore never tripped the bound and the loop spun for the whole
        thirty-minute budget (measured: 4,101,846 receive calls in 2 s)."""
        from stt_app.transcriber import funasr_provider as provider

        junk = ["not json"] * provider._MAX_UNUSABLE_FRAMES
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "so far", True),
                *junk,
                filler,
                *junk,
                filler,
                *junk,
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())

        message = str(excinfo.value)
        assert "frames" in message, message
        assert "so far" in message
        # It tripped inside the second block, not after all three.
        assert len(ws._events) > 0

    def test_a_flood_of_empty_objects_fails_too(self):
        from stt_app.transcriber import funasr_provider as provider

        ws = FakeWS(
            [
                _event("task-started"),
                *(["{}"] * (provider._MAX_UNUSABLE_FRAMES + 1)),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())
        assert "frames" in str(excinfo.value)

    def test_a_real_event_resets_the_bound(self):
        from stt_app.transcriber import funasr_provider as provider

        junk = ["not json"] * (provider._MAX_UNUSABLE_FRAMES - 1)
        ws = FakeWS(
            [
                _event("task-started"),
                *junk,
                _event("result-generated", "eins", False),
                *junk,
                _event("result-generated", "eins zwei", True),
                *junk,
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            assert t.transcribe_batch(_wav_bytes()) == "eins zwei"

    @pytest.mark.parametrize("terminal", ["task-finished", "result-generated"])
    def test_an_event_as_the_frame_after_the_bound_is_honoured(self, terminal):
        """The budget was spent one statement before the frame was looked
        at, so exactly `_MAX_UNUSABLE_FRAMES` junk frames followed by a real
        event discarded that event: a `task-finished` there was reported as
        "1001 frames in a row that were not events"."""
        from stt_app.transcriber import funasr_provider as provider

        junk = ["not json"] * provider._MAX_UNUSABLE_FRAMES
        if terminal == "task-finished":
            tail = [_event("task-finished")]
        else:
            tail = [_event("result-generated", "zwei", True), _event("task-finished")]
        events = [
            _event("task-started"),
            _event("result-generated", "eins", False),
            *junk,
            *tail,
        ]
        ws = FakeWS(events)
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            # A final with text replaces the partial of the same sentence; an
            # empty end (`task-finished` alone) keeps the last partial.
            expected = "eins" if terminal == "task-finished" else "zwei"
            assert t.transcribe_batch(_wav_bytes()) == expected

    @pytest.mark.parametrize(
        "frame",
        [
            b"\x00\x01",
            "[1, 2]",
            "42",
            "not json",
            _event("result-generated"),
            _event("result-generated", "", True),
            _event("result-generated", "   ", False),
            json.dumps(
                {
                    "header": {"event": "result-generated", "task_id": "t"},
                    "payload": {"output": {"text": ""}},
                }
            ),
        ],
        ids=[
            "binary",
            "json-list",
            "json-number",
            "not-json",
            "no-payload",
            "empty-final-nothing-pending",
            "whitespace-partial",
            "flat-empty-text",
        ],
    )
    def test_every_kind_of_unusable_frame_is_counted(self, frame):
        """Each of the reader's three skip arms spends the budget, and the
        transcript loop's own skip does too: a flood of any one kind fails
        one frame past the bound and succeeds at the bound. The last three
        passed a gate of `text or sentence_end` -- an empty final with no
        partial pending, a whitespace-only partial, an empty flat text --
        and each spun for the whole budget (measured: 1.0-1.4 million
        receive calls in 3 s against an instant fake)."""
        from stt_app.transcriber import funasr_provider as provider

        limit = provider._MAX_UNUSABLE_FRAMES
        at_the_bound = [
            _event("task-started"),
            *([frame] * limit),
            _event("task-finished"),
        ]
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(
            FunAsrTranscriber, "_connect", return_value=FakeWS(at_the_bound)
        ):
            assert t.transcribe_batch(_wav_bytes()) == ""

        past_the_bound = [
            _event("task-started"),
            *([frame] * (limit + 1)),
            _event("task-finished"),
        ]
        with (
            patch.object(
                FunAsrTranscriber, "_connect", return_value=FakeWS(past_the_bound)
            ),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())
        assert f"{limit + 1} frames" in str(excinfo.value)

    def test_one_junk_frame_past_the_bound_still_fails(self):
        from stt_app.transcriber import funasr_provider as provider

        events = [
            _event("task-started"),
            *(["not json"] * (provider._MAX_UNUSABLE_FRAMES + 1)),
            _event("task-finished"),
        ]
        ws = FakeWS(events)
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())
        assert f"{provider._MAX_UNUSABLE_FRAMES + 1} frames" in str(excinfo.value)

    @pytest.mark.parametrize(
        "frame",
        [
            json.dumps({"header": {"event": "result-generated", "task_id": "t"}}),
            json.dumps(
                {
                    "header": {"event": "result-generated", "task_id": "t"},
                    "payload": 7,
                }
            ),
            json.dumps(
                {
                    "header": {"event": "result-generated", "task_id": "t"},
                    "payload": {
                        "output": {"sentence": {"text": "", "sentence_end": False}}
                    },
                }
            ),
        ],
        ids=["no-payload", "payload-not-an-object", "empty-partial"],
    )
    def test_a_result_generated_that_carries_nothing_is_counted(self, frame):
        """`budget.reset()` ran for every `result-generated` before the frame
        was inspected, so a flood of them that carried no text and closed no
        sentence spun for the whole thirty-minute budget with the bound in
        place -- measured against an instant fake: 1.4 million receive calls
        in 2 s. Such a frame is now spent like any other frame that is not an
        event."""
        from stt_app.transcriber import funasr_provider as provider

        limit = provider._MAX_UNUSABLE_FRAMES
        at_the_bound = [
            _event("task-started"),
            _event("result-generated", "so far", True),
            *([frame] * limit),
            _event("task-finished"),
        ]
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(
            FunAsrTranscriber, "_connect", return_value=FakeWS(at_the_bound)
        ):
            assert t.transcribe_batch(_wav_bytes()) == "so far"

        past_the_bound = [
            _event("task-started"),
            _event("result-generated", "so far", True),
            *([frame] * (limit + 1)),
            _event("task-finished"),
        ]
        ws = FakeWS(past_the_bound)
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())

        message = str(excinfo.value)
        assert f"{limit + 1} frames" in message
        assert "so far" in message, "the text already received was discarded"

    def test_an_empty_result_generated_does_not_reset_the_bound(self):
        """The same hole as the empty-object case, reached through a header
        that names a real event: one of these after every thousand junk
        frames restarted the count forever."""
        from stt_app.transcriber import funasr_provider as provider

        junk = ["not json"] * provider._MAX_UNUSABLE_FRAMES
        empty = json.dumps({"header": {"event": "result-generated", "task_id": "t"}})
        ws = FakeWS(
            [
                _event("task-started"),
                *junk,
                empty,
                *junk,
                empty,
                *junk,
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())

        assert "frames" in str(excinfo.value)
        # It tripped inside the second block, not after all three.
        assert len(ws._events) > 0

    def test_a_heartbeat_flood_is_deliberately_not_bounded(self):
        """A heartbeat is the server saying it is alive, so it counts as an
        event however many arrive: this provider asks for heartbeats, and a
        long pause in a long recording is exactly when a run of them is
        expected. Only the request's frame total and the deadline bound
        them."""
        from stt_app.transcriber import funasr_provider as provider

        heartbeat = json.dumps(
            {
                "header": {"event": "result-generated", "task_id": "t"},
                "payload": {
                    "output": {"sentence": {"heartbeat": True, "sentence_id": 0}}
                },
            }
        )
        ws = FakeWS(
            [
                _event("task-started"),
                *([heartbeat] * (provider._MAX_UNUSABLE_FRAMES * 2 + 1)),
                _event("result-generated", "endlich", True),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            assert t.transcribe_batch(_wav_bytes()) == "endlich"

    @pytest.mark.parametrize("before_upload", [True, False])
    def test_a_shutdown_ends_the_receive_loop(self, before_upload):
        from stt_app.transcriber.base import (
            request_transcription_shutdown,
            reset_transcription_shutdown_for_tests,
        )

        class _ShutdownDuringRecv(FakeWS):
            def recv(self):
                if before_upload or self.sent_binary:
                    request_transcription_shutdown()
                return super().recv()

        ws = _ShutdownDuringRecv(
            [
                _event("task-started"),
                _event("result-generated", "so far", True),
                *(["not json"] * 50),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        try:
            with (
                patch.object(FunAsrTranscriber, "_connect", return_value=ws),
                pytest.raises(
                    TranscriptionCanceled if before_upload else TranscriptionError
                ) as excinfo,
            ):
                t.transcribe_batch(_wav_bytes())
        finally:
            reset_transcription_shutdown_for_tests()
        assert "shutting down" in str(excinfo.value)
        assert ws.closed
        if before_upload:
            assert not ws.sent_binary
            assert len(ws._events) == 51
        else:
            assert ws.sent_binary
            assert "so far" in str(excinfo.value)
            assert len(ws._events) == 50

    def test_the_budget_is_re_read_on_every_frame(self, monkeypatch):
        """A `remaining` computed once outside the loop is the hang B3 measured."""
        from stt_app.transcriber import funasr_provider as provider

        now = [0.0]

        def _monotonic():
            now[0] += 1.0
            return now[0]

        monkeypatch.setattr(time, "monotonic", _monotonic)
        monkeypatch.setattr(provider, "FUNASR_BATCH_MAX_WAIT_S", 5.0)
        ws = FakeWS(
            [
                _event("task-started"),
                *(["not json"] * 20),
                _event("result-generated", "late", True),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError, match="did not finish"),
        ):
            t.transcribe_batch(_wav_bytes())


class TestFunAsrTranscriptSize:
    """The frame bound cannot cover a flood of *usable* frames: each one is
    the service saying something, so it legitimately resets the count. The
    accumulated text therefore needs a bound of its own -- measured with an
    instant fake, 111 MB of Python heap in 2.5 s and ~100 GB extrapolated
    over the thirty-minute budget."""

    def test_a_flood_of_finalized_sentences_fails_instead_of_growing(self, monkeypatch):
        from stt_app.transcriber import funasr_provider as provider

        monkeypatch.setattr(provider, "_MAX_TRANSCRIPT_CHARS", 40)
        sentence = _event("result-generated", "zehnzeichen", True)
        ws = FakeWS(
            [
                _event("task-started"),
                *([sentence] * 100),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError) as excinfo,
        ):
            t.transcribe_batch(_wav_bytes())

        message = str(excinfo.value)
        assert "more transcript text than a recording can hold" in message
        # The text it did receive is named, like every other failure here.
        assert "zehnzeichen" in message
        # It stopped at the bound instead of reading all hundred frames.
        assert len(ws._events) > 90, message

    def test_one_enormous_partial_is_bounded_too(self, monkeypatch):
        """The cap is on the accumulated characters, not on the sentence
        count, so a single frame carrying megabytes trips it as well."""
        from stt_app.transcriber import funasr_provider as provider

        monkeypatch.setattr(provider, "_MAX_TRANSCRIPT_CHARS", 40)
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "w" * 200, False),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=ws),
            pytest.raises(TranscriptionError, match="more transcript text"),
        ):
            t.transcribe_batch(_wav_bytes())

    def test_a_normal_dictation_is_nowhere_near_the_bound(self):
        """The derivation of the constant, in executable form: a recording
        that fills the whole budget at a fast 200 words per minute and 8
        characters per word carries 48,000 characters. Lowering the cap
        towards that number would start truncating real dictation, which is
        a far worse failure than the memory growth it is there to stop."""
        from stt_app.config import FUNASR_BATCH_MAX_WAIT_S
        from stt_app.transcriber import funasr_provider as provider

        longest_plausible = FUNASR_BATCH_MAX_WAIT_S / 60 * 200 * 8
        cap = provider._MAX_TRANSCRIPT_CHARS

        assert cap >= 40 * longest_plausible


class TestFunAsrRunTask:
    def test_the_run_task_asks_for_the_documented_heartbeat(self):
        ws = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "ok", True),
                _event("task-finished"),
            ]
        )
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=ws):
            t.transcribe_batch(_wav_bytes())

        run = json.loads(ws.sent_text[0])
        assert run["payload"]["parameters"]["heartbeat"] is True


class TestFunAsrWave5Boundaries:
    def test_an_empty_final_that_closes_a_pending_partial_still_resets_the_bound(self):
        """The frame that changes state -- a final with no text closing the
        partial before it -- is an event; only one that changes nothing is
        spent. Gating on `text` alone would spend it and fail a session
        whose junk happened to surround such a final."""
        from stt_app.transcriber import funasr_provider as provider

        limit = provider._MAX_UNUSABLE_FRAMES
        events = [
            _event("task-started"),
            *(["not json"] * limit),
            _event("result-generated", "hallo", False),
            *(["not json"] * limit),
            _event("result-generated", "", True),
            *(["not json"] * limit),
            _event("task-finished"),
        ]
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=FakeWS(events)):
            assert t.transcribe_batch(_wav_bytes()) == "hallo"

    def test_the_transcript_bound_counts_the_separators_it_returns(self, monkeypatch):
        """Two million one-character sentences came back as 3,999,999
        characters: the join's separators were not in the running total, so
        the transcript handed back was twice the cap."""
        from stt_app.transcriber import funasr_provider as provider

        monkeypatch.setattr(provider, "_MAX_TRANSCRIPT_CHARS", 40)
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        exactly = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "a" * 20, True),
                _event("result-generated", "b" * 19, True),
                _event("task-finished"),
            ]
        )
        with patch.object(FunAsrTranscriber, "_connect", return_value=exactly):
            assert t.transcribe_batch(_wav_bytes()) == "a" * 20 + " " + "b" * 19

        one_over = FakeWS(
            [
                _event("task-started"),
                _event("result-generated", "a" * 20, True),
                _event("result-generated", "b" * 20, True),
                _event("task-finished"),
            ]
        )
        with (
            patch.object(FunAsrTranscriber, "_connect", return_value=one_over),
            pytest.raises(TranscriptionError, match="more transcript text"),
        ):
            t.transcribe_batch(_wav_bytes())

    @pytest.mark.parametrize(
        ("error_message", "error_code", "expected"),
        [
            (
                "   ",
                "Throttling.RateQuota",
                "Fun-ASR task failed: Throttling.RateQuota",
            ),
            ("\n", "Throttling.RateQuota", "Fun-ASR task failed: Throttling.RateQuota"),
            (
                {"message": ""},
                "Throttling.RateQuota",
                "Fun-ASR task failed: Throttling.RateQuota",
            ),
            (
                {"message": "   "},
                "Throttling.RateQuota",
                "Fun-ASR task failed: Throttling.RateQuota",
            ),
            (
                "quota exceeded",
                "Throttling.RateQuota",
                "Fun-ASR task failed: quota exceeded",
            ),
            (
                {"request_id": "abc"},
                "Throttling.RateQuota",
                "Fun-ASR task failed: Throttling.RateQuota",
            ),
            (
                {"request_id": "abc"},
                "",
                'Fun-ASR task failed: {"request_id": "abc"}',
            ),
            ("", 429, "Fun-ASR task failed: 429"),
            ("   ", "   ", "Fun-ASR task failed."),
            ({}, None, "Fun-ASR task failed."),
            (None, None, "Fun-ASR task failed."),
        ],
        ids=[
            "blank-message",
            "newline-message",
            "object-with-empty-message",
            "object-with-blank-message",
            "message-wins-over-code",
            "code-wins-over-object-without-text",
            "object-dumped-when-nothing-else",
            "numeric-code",
            "both-blank",
            "empty-object",
            "neither",
        ],
    )
    def test_a_blank_message_does_not_hide_the_error_code(
        self, error_message, error_code, expected
    ):
        """`error_message or error_code` let a blank message -- "   ", or
        `{"message": ""}` -- hide the one diagnostic the service sent
        (measured: "Fun-ASR task failed." for a header carrying
        `Throttling.RateQuota`)."""
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        header: dict = {"event": "task-failed", "task_id": "t"}
        if error_message is not None:
            header["error_message"] = error_message
        if error_code is not None:
            header["error_code"] = error_code

        assert t._fail_message({"header": header}) == expected


class TestFunAsrWave6Boundaries:
    @staticmethod
    def _transcribe(events):
        t = FunAsrTranscriber(api_key="sk", language_mode="en")
        with patch.object(FunAsrTranscriber, "_connect", return_value=FakeWS(events)):
            return t.transcribe_batch(_wav_bytes())

    @staticmethod
    def _heartbeat():
        return json.dumps(
            {
                "header": {"event": "result-generated", "task_id": "t"},
                "payload": {"output": {"sentence": {"heartbeat": True}}},
            }
        )

    @pytest.mark.parametrize(
        "shape",
        [
            "the same partial over and over",
            "two partials alternating",
            "a real final every thousand junk frames",
            "heartbeats without end",
        ],
    )
    def test_a_flood_of_event_bearing_frames_is_bounded_in_total(
        self, monkeypatch, shape
    ):
        """The frame bound counts *consecutive* unusable frames, so every
        frame that counts as an event resets it: the same partial repeated,
        two partials alternating, a real final after each thousand junk
        frames and heartbeats without end all ran to the thirty-minute
        deadline with a core and the single transcription worker pinned
        (measured against an instant fake: 0.9-1.3 million receive calls in
        3 s). The frames one request receives are bounded on their own."""
        from stt_app.transcriber import funasr_provider as provider

        monkeypatch.setattr(provider, "_MAX_FRAMES_PER_REQUEST", 5000)
        partial = _event("result-generated", "abc", False)
        block = {
            "the same partial over and over": [partial],
            "two partials alternating": [
                partial,
                _event("result-generated", "abd", False),
            ],
            "a real final every thousand junk frames": [
                *(["not json"] * provider._MAX_UNUSABLE_FRAMES),
                _event("result-generated", "x", True),
            ],
            "heartbeats without end": [self._heartbeat()],
        }[shape]
        repeats = 5000 // len(block) + 2
        events = [_event("task-started"), *(block * repeats), _event("task-finished")]

        with pytest.raises(TranscriptionError, match="more than 5,000 frames"):
            self._transcribe(events)

    def test_the_frame_total_allows_exactly_the_bound(self, monkeypatch):
        """The transcript loop's budget counts the frames after
        `task-started`: 49 partials and the `task-finished` are 50 frames,
        which a bound of 50 admits; one more partial trips it, and the
        failure names the partial received so far."""
        from stt_app.transcriber import funasr_provider as provider

        monkeypatch.setattr(provider, "_MAX_FRAMES_PER_REQUEST", 50)
        partial = _event("result-generated", "abc", False)
        events = [_event("task-started"), *([partial] * 49), _event("task-finished")]
        assert self._transcribe(events) == "abc"

        events = [_event("task-started"), *([partial] * 50), _event("task-finished")]
        with pytest.raises(TranscriptionError, match="more than 50 frames") as excinfo:
            self._transcribe(events)
        assert "abc" in str(excinfo.value), "the partial received so far is not named"

    def test_the_separator_before_a_trailing_partial_is_counted(self, monkeypatch):
        """The join at the end separates a pending partial from the finals
        before it too. Counted for finals only, a session ending on a
        partial handed back one character over the cap -- the bound is on
        the transcript returned, and it was not."""
        from stt_app.transcriber import funasr_provider as provider

        monkeypatch.setattr(provider, "_MAX_TRANSCRIPT_CHARS", 40)
        exactly = [
            _event("task-started"),
            _event("result-generated", "a" * 20, True),
            _event("result-generated", "b" * 19, False),
            _event("task-finished"),
        ]
        assert self._transcribe(exactly) == "a" * 20 + " " + "b" * 19

        one_over = [
            _event("task-started"),
            _event("result-generated", "a" * 20, True),
            _event("result-generated", "b" * 20, False),
            _event("task-finished"),
        ]
        with pytest.raises(TranscriptionError, match="more transcript text"):
            self._transcribe(one_over)
