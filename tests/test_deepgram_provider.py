"""Tests for Deepgram transcription provider."""

from __future__ import annotations

import contextlib
import itertools
import json
import logging
import math
import queue
import threading
import time
import urllib.error
from unittest.mock import patch

import pytest
from websocket import WebSocketConnectionClosedException

from stt_app.config import AUDIO_BLOCK_DURATION_MS, AUDIO_INPUT_BUFFER_S
from stt_app.transcriber import deepgram_provider
from stt_app.transcriber.base import IncompleteStreamError, TranscriptionError
from stt_app.transcriber.deepgram_provider import (
    DEFAULT_DEEPGRAM_MODEL,
    DeepgramTranscriber,
)

# ---------------------------------------------------------------------------
# Helpers: fake HTTP responses
# ---------------------------------------------------------------------------


def _make_fake_response(body: dict | bytes, status: int = 200):
    """Create a fake urllib response context manager."""
    encoded = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")

    class FakeResponse:
        def __init__(self):
            self.status = status

        def read(self):
            return encoded

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    return FakeResponse()


def _deepgram_response(transcript: str = "hello world", confidence: float = 0.99):
    """Build a minimal Deepgram API response body."""
    return {
        "results": {
            "channels": [
                {
                    "alternatives": [
                        {
                            "transcript": transcript,
                            "confidence": confidence,
                        }
                    ]
                }
            ]
        }
    }


# ---------------------------------------------------------------------------
# Tests: constructor validation
# ---------------------------------------------------------------------------


class TestDeepgramTranscriberInit:
    def test_missing_api_key_raises(self):
        with pytest.raises(TranscriptionError, match="API key is missing"):
            DeepgramTranscriber(api_key="")

    def test_none_api_key_raises(self):
        with pytest.raises(TranscriptionError, match="API key is missing"):
            DeepgramTranscriber(api_key=None)

    def test_valid_api_key_accepted(self):
        t = DeepgramTranscriber(api_key="test-key")
        assert t._api_key == "test-key"

    def test_default_model(self):
        t = DeepgramTranscriber(api_key="key")
        assert t._model == DEFAULT_DEEPGRAM_MODEL

    def test_custom_model(self):
        t = DeepgramTranscriber(api_key="key", model="nova-3-medical")
        assert t._model == "nova-3-medical"

    def test_default_language_mode(self):
        t = DeepgramTranscriber(api_key="key")
        assert t._language_mode == "auto"

    def test_custom_language_mode(self):
        t = DeepgramTranscriber(api_key="key", language_mode="de")
        assert t._language_mode == "de"

    def test_language_not_supported_by_selected_model_falls_back_to_auto(self):
        t = DeepgramTranscriber(
            api_key="key",
            language_mode="zz",
            model="nova-3",
        )

        assert t._language_mode == "auto"


# ---------------------------------------------------------------------------
# Tests: batch transcription
# ---------------------------------------------------------------------------


class TestDeepgramTranscribeBatch:
    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_transcribe_bytes(self, mock_urlopen):
        """Transcription with raw WAV bytes."""
        mock_urlopen.return_value = _make_fake_response(
            _deepgram_response("Hallo Welt")
        )
        t = DeepgramTranscriber(api_key="test-key", language_mode="de")

        result = t.transcribe_batch(b"RIFF fake wav data")
        assert result == "Hallo Welt"

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_transcribe_file_path(self, mock_urlopen, tmp_path):
        """Transcription with a file path reads the file."""
        mock_urlopen.return_value = _make_fake_response(
            _deepgram_response("hello world")
        )
        t = DeepgramTranscriber(api_key="test-key")

        wav = tmp_path / "test.wav"
        wav.write_bytes(b"RIFF fake wav data")

        result = t.transcribe_batch(str(wav))
        assert result == "hello world"

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_progress_callback_reports_remote_wait(self, mock_urlopen):
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("done"))
        progress: list[str] = []
        t = DeepgramTranscriber(api_key="test-key")
        t.set_progress_callback(progress.append)

        result = t.transcribe_batch(b"RIFF fake")

        assert result == "done"
        assert progress == [
            "Uploading audio to Deepgram and waiting for transcription..."
        ]

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_transcribe_path_object(self, mock_urlopen, tmp_path):
        """Transcription with a Path object."""
        mock_urlopen.return_value = _make_fake_response(
            _deepgram_response("test output")
        )
        t = DeepgramTranscriber(api_key="test-key")

        wav = tmp_path / "test.wav"
        wav.write_bytes(b"RIFF fake wav data")

        result = t.transcribe_batch(wav)
        assert result == "test output"

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_transcribe_empty_result(self, mock_urlopen):
        """Empty transcript text returns empty string."""
        mock_urlopen.return_value = _make_fake_response(_deepgram_response(""))
        t = DeepgramTranscriber(api_key="test-key")
        result = t.transcribe_batch(b"RIFF fake")
        assert result == ""

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_transcribe_strips_whitespace(self, mock_urlopen):
        """Result text is stripped of whitespace."""
        mock_urlopen.return_value = _make_fake_response(
            _deepgram_response("  trimmed text  ")
        )
        t = DeepgramTranscriber(api_key="test-key")
        result = t.transcribe_batch(b"RIFF fake")
        assert result == "trimmed text"

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_auto_language_sends_detect_language(self, mock_urlopen):
        """Auto language mode sends detect_language=true query param."""
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("ok"))
        t = DeepgramTranscriber(api_key="key", language_mode="auto")
        t.transcribe_batch(b"RIFF fake")

        # Inspect the URL passed to urlopen.
        call_args = mock_urlopen.call_args
        req = call_args[0][0]
        assert "detect_language=true" in req.full_url

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_explicit_language_sends_language_param(self, mock_urlopen):
        """Explicit language mode sends language=<code> query param."""
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("ok"))
        t = DeepgramTranscriber(api_key="key", language_mode="de")
        t.transcribe_batch(b"RIFF fake")

        call_args = mock_urlopen.call_args
        req = call_args[0][0]
        assert "language=de" in req.full_url
        assert "detect_language" not in req.full_url

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_model_sent_in_query_params(self, mock_urlopen):
        """The selected model is sent as a query parameter."""
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("ok"))
        t = DeepgramTranscriber(api_key="key", model="nova-3-medical")
        t.transcribe_batch(b"RIFF fake")

        call_args = mock_urlopen.call_args
        req = call_args[0][0]
        assert "model=nova-3-medical" in req.full_url

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_custom_vocabulary_sends_keyterm_for_nova_3(self, mock_urlopen):
        """nova-3 uses the repeated keyterm query parameter."""
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("ok"))
        t = DeepgramTranscriber(
            api_key="key",
            model="nova-3",
            custom_vocabulary="Kubernetes, Splunk SOAR",
        )
        t.transcribe_batch(b"RIFF fake")

        req = mock_urlopen.call_args[0][0]
        query = urllib.parse.urlparse(req.full_url).query
        params = urllib.parse.parse_qs(query)
        assert params["keyterm"] == ["Kubernetes", "Splunk SOAR"]
        assert "keywords" not in params

    def test_keyterms_over_the_token_limit_drop_from_the_end(self):
        # Deepgram answers more than 500 tokens of keyterms with an error. Each
        # 12-letter term is estimated at 5 tokens, so 80 of 100 fit the 400
        # budget and the last 20 are dropped.
        terms = [f"Termnumber{index:02d}" for index in range(100)]
        kept, dropped = deepgram_provider.fit_keyterms(terms)
        assert kept == terms[:80]
        assert dropped == 20
        assert deepgram_provider.fit_keyterms(terms[:10]) == (terms[:10], 0)

    def test_an_enormous_first_term_does_not_cost_the_whole_list(self):
        short = [f"Term{index}" for index in range(10)]
        kept, dropped = deepgram_provider.fit_keyterms(["x" * 3000, *short])
        assert kept == short
        assert dropped == 1

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_batch_request_stays_under_the_keyterm_limit_and_logs_once(
        self, mock_urlopen, caplog
    ):
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("ok"))
        terms = [f"Termnumber{index:02d}" for index in range(100)]
        with caplog.at_level(logging.WARNING, logger=deepgram_provider.logger.name):
            t = DeepgramTranscriber(
                api_key="key", model="nova-3", custom_vocabulary=", ".join(terms)
            )
            t.transcribe_batch(b"RIFF fake")
            t.transcribe_batch(b"RIFF fake")

        for call in mock_urlopen.call_args_list:
            query = urllib.parse.urlparse(call[0][0].full_url).query
            assert urllib.parse.parse_qs(query)["keyterm"] == terms[:80]
        warnings = [r for r in caplog.records if "20 term(s)" in r.getMessage()]
        assert len(warnings) == 1

    def test_stream_request_stays_under_the_keyterm_limit(self, monkeypatch):
        _FakeWebSocketApp.instances = []
        terms = [f"Termnumber{index:02d}" for index in range(100)]
        t = DeepgramTranscriber(
            api_key="key", model="nova-3", custom_vocabulary=", ".join(terms)
        )
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        t.start_stream()
        ws = _FakeWebSocketApp.instances[-1]
        query = urllib.parse.urlparse(ws.url).query
        assert urllib.parse.parse_qs(query)["keyterm"] == terms[:80]
        t.abort_stream()

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_empty_custom_vocabulary_omits_vocabulary_params(self, mock_urlopen):
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("ok"))
        t = DeepgramTranscriber(api_key="key", model="nova-3")
        t.transcribe_batch(b"RIFF fake")

        req = mock_urlopen.call_args[0][0]
        assert "keyterm" not in req.full_url
        assert "keywords" not in req.full_url

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_authorization_header_set(self, mock_urlopen):
        """Authorization header uses 'Token <key>' format."""
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("ok"))
        t = DeepgramTranscriber(api_key="my-secret-key")
        t.transcribe_batch(b"RIFF fake")

        call_args = mock_urlopen.call_args
        req = call_args[0][0]
        assert req.get_header("Authorization") == "Token my-secret-key"

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_content_type_header_set(self, mock_urlopen):
        """Content-Type header is set to audio/wav."""
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("ok"))
        t = DeepgramTranscriber(api_key="key")
        t.transcribe_batch(b"RIFF fake")

        call_args = mock_urlopen.call_args
        req = call_args[0][0]
        assert req.get_header("Content-type") == "audio/wav"

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_imported_flac_uses_matching_content_type(self, mock_urlopen, tmp_path):
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("ok"))
        audio_path = tmp_path / "recording.flac"
        audio_path.write_bytes(b"flac-data")

        DeepgramTranscriber(api_key="key").transcribe_batch(audio_path)

        request = mock_urlopen.call_args[0][0]
        assert request.get_header("Content-type") == "audio/flac"


# ---------------------------------------------------------------------------
# Tests: response parsing
# ---------------------------------------------------------------------------


class TestDeepgramResponseParsing:
    def test_extract_transcript_normal(self):
        body = _deepgram_response("hello world")
        assert DeepgramTranscriber._extract_transcript(body) == "hello world"

    def test_extract_transcript_empty_channels(self):
        body = {"results": {"channels": []}}
        assert DeepgramTranscriber._extract_transcript(body) == ""

    def test_extract_transcript_empty_alternatives(self):
        body = {"results": {"channels": [{"alternatives": []}]}}
        assert DeepgramTranscriber._extract_transcript(body) == ""

    def test_extract_transcript_missing_results(self):
        body = {}
        assert DeepgramTranscriber._extract_transcript(body) == ""

    def test_extract_transcript_malformed(self):
        body = {"results": "not a dict"}
        assert DeepgramTranscriber._extract_transcript(body) == ""

    def test_extract_transcript_no_transcript_field(self):
        body = {"results": {"channels": [{"alternatives": [{"confidence": 0.9}]}]}}
        assert DeepgramTranscriber._extract_transcript(body) == ""


# ---------------------------------------------------------------------------
# Tests: error handling
# ---------------------------------------------------------------------------


class TestDeepgramErrorHandling:
    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_http_401_gives_auth_error(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="", code=401, msg="Unauthorized", hdrs={}, fp=None
        )
        t = DeepgramTranscriber(api_key="bad-key")
        with pytest.raises(TranscriptionError, match=r"Authentication failed.*401"):
            t.transcribe_batch(b"RIFF fake")

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_http_402_gives_credits_error(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="", code=402, msg="Payment Required", hdrs={}, fp=None
        )
        t = DeepgramTranscriber(api_key="key")
        with pytest.raises(TranscriptionError, match=r"Insufficient credits.*402"):
            t.transcribe_batch(b"RIFF fake")

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_http_429_gives_rate_limit_error(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="", code=429, msg="Too Many Requests", hdrs={}, fp=None
        )
        t = DeepgramTranscriber(api_key="key")
        with pytest.raises(TranscriptionError, match=r"Rate limit.*429"):
            t.transcribe_batch(b"RIFF fake")

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_http_500_gives_generic_error(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="", code=500, msg="Internal Server Error", hdrs={}, fp=None
        )
        t = DeepgramTranscriber(api_key="key")
        with pytest.raises(TranscriptionError, match="HTTP 500"):
            t.transcribe_batch(b"RIFF fake")

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_ssl_error_gives_actionable_message(self, mock_urlopen):
        """SSL errors produce a message mentioning Zscaler/proxy."""
        mock_urlopen.side_effect = Exception("ssl: certificate_verify_failed")
        t = DeepgramTranscriber(api_key="key")
        with pytest.raises(TranscriptionError, match=r"SSL.*Zscaler"):
            t.transcribe_batch(b"RIFF fake")

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_generic_exception_wrapped(self, mock_urlopen):
        mock_urlopen.side_effect = ConnectionError("Network unreachable")
        t = DeepgramTranscriber(api_key="key")
        with pytest.raises(TranscriptionError, match="Network unreachable"):
            t.transcribe_batch(b"RIFF fake")


# ---------------------------------------------------------------------------
# Tests: connection test
# ---------------------------------------------------------------------------


class TestDeepgramConnectionTest:
    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_successful_connection(self, mock_urlopen):
        mock_urlopen.return_value = _make_fake_response({"projects": []}, status=200)
        t = DeepgramTranscriber(api_key="key")
        ok, msg = t.test_connection()
        assert ok is True
        assert "valid" in msg.lower()

    @pytest.mark.parametrize(
        ("payload", "message_part"),
        [
            (b"<html><title>Proxy sign-in</title></html>", "HTML page"),
            (b"{}", "projects"),
            (b'{"projects": {}}', "projects"),
        ],
    )
    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_connection_refuses_non_provider_success(
        self, mock_urlopen, payload, message_part
    ):
        mock_urlopen.return_value = _make_fake_response(payload, status=200)
        t = DeepgramTranscriber(api_key="placeholder")

        ok, message = t.test_connection()

        assert not ok
        assert message_part in message

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_auth_failure(self, mock_urlopen):
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="", code=401, msg="Unauthorized", hdrs={}, fp=None
        )
        t = DeepgramTranscriber(api_key="bad-key")
        ok, msg = t.test_connection()
        assert ok is False
        assert "401" in msg

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_connection_error(self, mock_urlopen):
        mock_urlopen.side_effect = ConnectionError("timeout")
        t = DeepgramTranscriber(api_key="key")
        ok, msg = t.test_connection()
        assert ok is False
        assert "timeout" in msg.lower()

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_ssl_error_in_connection_test(self, mock_urlopen):
        mock_urlopen.side_effect = Exception("certificate_verify_failed")
        t = DeepgramTranscriber(api_key="key")
        ok, msg = t.test_connection()
        assert ok is False
        assert "ssl" in msg.lower()

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_connection_test_url(self, mock_urlopen):
        """Connection test uses the /projects endpoint."""
        mock_urlopen.return_value = _make_fake_response({"projects": []})
        t = DeepgramTranscriber(api_key="key")
        t.test_connection()

        call_args = mock_urlopen.call_args
        req = call_args[0][0]
        assert "/projects" in req.full_url

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_connection_test_auth_header(self, mock_urlopen):
        """Connection test sends correct Authorization header."""
        mock_urlopen.return_value = _make_fake_response({"projects": []})
        t = DeepgramTranscriber(api_key="my-key")
        t.test_connection()

        call_args = mock_urlopen.call_args
        req = call_args[0][0]
        assert req.get_header("Authorization") == "Token my-key"


# ---------------------------------------------------------------------------
# Tests: streaming
# ---------------------------------------------------------------------------


class _FakeABNF:
    OPCODE_BINARY = 2


class _FakeWebSocketApp:
    instances = []
    finalize_message = None
    finalize_delay_s = 0.0
    close_after_finalize = False
    binary_send_started: threading.Event | None = None
    release_binary_send: threading.Event | None = None

    def __init__(self, url, header, on_open, on_message, on_error, on_close):
        self.url = url
        self.header = header
        self.on_open = on_open
        self.on_message = on_message
        self.on_error = on_error
        self.on_close = on_close
        self.send_calls = []
        self.closed = False
        _FakeWebSocketApp.instances.append(self)

    def run_forever(self):
        self.on_open(self)

    def send(self, payload, opcode=None):
        self.send_calls.append((payload, opcode))
        if opcode == _FakeABNF.OPCODE_BINARY:
            if _FakeWebSocketApp.binary_send_started is not None:
                _FakeWebSocketApp.binary_send_started.set()
            if _FakeWebSocketApp.release_binary_send is not None:
                assert _FakeWebSocketApp.release_binary_send.wait(timeout=2.0)
        if payload == json.dumps({"type": "CloseStream"}):
            self.complete_stream()
            return
        if (
            payload == json.dumps({"type": "Finalize"})
            and _FakeWebSocketApp.finalize_message is not None
        ):

            def deliver():
                if self.closed:
                    return
                self.on_message(self, _FakeWebSocketApp.finalize_message)
                if _FakeWebSocketApp.close_after_finalize and not self.closed:
                    self.server_close()

            if _FakeWebSocketApp.finalize_delay_s > 0:
                timer = threading.Timer(_FakeWebSocketApp.finalize_delay_s, deliver)
                timer.daemon = True
                timer.start()
            else:
                deliver()

    def close(self):
        """The app's own close of the socket (`on_close` only)."""
        self.closed = True
        self.on_close(self, 1000, "closed")

    def complete_stream(self, code: int = 1000):
        self.on_message(
            self,
            json.dumps({"type": "Metadata", "request_id": "test", "duration": 0.0}),
        )
        self.server_close(code)

    def server_close(self, code: int = 1000, reason: str = ""):
        """A close frame of the server, as websocket-client 1.9.2 delivers it.

        `on_error` first, with an exception whose `status_code` is the close
        code (also for a normal close), then `on_close`.
        """
        self.closed = True
        message = (
            "Connection closed normally (code 1000)"
            if code == 1000
            else f"Connection closed (code {code})"
        )
        error = WebSocketConnectionClosedException(message)
        error.status_code = code
        error.reason = reason
        self.on_error(self, error)
        self.on_close(self, code, reason)


class _FakeWebSocketModule:
    ABNF = _FakeABNF
    WebSocketApp = _FakeWebSocketApp


def _wait_for(condition, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("Condition was not met within timeout.")


class TestDeepgramStreaming:
    def test_push_without_start_raises(self):
        t = DeepgramTranscriber(api_key="key")
        with pytest.raises(TranscriptionError, match="not active"):
            t.push_audio_chunk(b"data")

    def test_auto_language_streams_with_multi(self, monkeypatch):
        """Streaming auto mode uses language=multi, not detect_language."""
        _FakeWebSocketApp.instances = []
        t = DeepgramTranscriber(api_key="key", language_mode="auto")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        t.start_stream()
        ws = _FakeWebSocketApp.instances[-1]
        assert "language=multi" in ws.url
        assert "detect_language" not in ws.url
        t.abort_stream()

    def test_explicit_language_streams_with_language_param(self, monkeypatch):
        _FakeWebSocketApp.instances = []
        t = DeepgramTranscriber(api_key="key", language_mode="de")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        t.start_stream()
        ws = _FakeWebSocketApp.instances[-1]
        assert "language=de" in ws.url
        t.abort_stream()

    def test_custom_vocabulary_streams_with_keyterm_for_nova_3(self, monkeypatch):
        _FakeWebSocketApp.instances = []
        t = DeepgramTranscriber(
            api_key="key",
            model="nova-3",
            custom_vocabulary="Kubernetes, Splunk SOAR",
        )
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        t.start_stream()
        ws = _FakeWebSocketApp.instances[-1]
        query = urllib.parse.urlparse(ws.url).query
        params = urllib.parse.parse_qs(query)
        assert params["keyterm"] == ["Kubernetes", "Splunk SOAR"]
        assert "keywords" not in params
        t.abort_stream()

    def test_streaming_lifecycle(self, monkeypatch):
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        _FakeWebSocketApp.finalize_delay_s = 0.0
        _FakeWebSocketApp.close_after_finalize = False
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)
        partials = []

        t.start_stream(on_partial=partials.append)
        ws = _FakeWebSocketApp.instances[-1]
        assert ws is not None

        t.push_audio_chunk(b"abcd")
        _wait_for(lambda: ws.send_calls)
        assert ws.send_calls[-1][0] == b"abcd"
        assert ws.send_calls[-1][1] == _FakeABNF.OPCODE_BINARY

        ws.on_message(
            ws,
            json.dumps(
                {
                    "channel": {"alternatives": [{"transcript": "hello"}]},
                    "is_final": False,
                }
            ),
        )
        ws.on_message(
            ws,
            json.dumps(
                {
                    "channel": {"alternatives": [{"transcript": "hello world"}]},
                    "is_final": True,
                }
            ),
        )

        final = t.stop_stream()
        assert final == "hello world"
        assert any("hello" in p for p in partials)
        assert ws.closed is True

    def test_start_stream_twice_raises(self, monkeypatch):
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        _FakeWebSocketApp.finalize_delay_s = 0.0
        _FakeWebSocketApp.close_after_finalize = False
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        t.start_stream()
        with pytest.raises(TranscriptionError, match="already active"):
            t.start_stream()
        t.abort_stream()

    def test_stop_without_active_session_raises(self):
        t = DeepgramTranscriber(api_key="key")
        with pytest.raises(TranscriptionError, match="not active"):
            t.stop_stream()

    def test_on_error_callback_receives_runtime_error(self, monkeypatch):
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        _FakeWebSocketApp.finalize_delay_s = 0.0
        _FakeWebSocketApp.close_after_finalize = False
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)
        errors = []

        t.start_stream(on_error=errors.append)
        ws = _FakeWebSocketApp.instances[-1]
        ws.on_error(ws, RuntimeError("socket lost"))

        assert errors == ["Deepgram streaming failed: socket lost"]
        t.abort_stream()

    @staticmethod
    def _open_stream(monkeypatch, finalize_text: str | None, api_key: str = "key"):
        """A started session on the fake socket; `finalize_text` None = no answer."""
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = (
            None
            if finalize_text is None
            else json.dumps(
                {
                    "type": "Results",
                    "from_finalize": True,
                    "channel": {"alternatives": [{"transcript": finalize_text}]},
                    "is_final": True,
                }
            )
        )
        _FakeWebSocketApp.finalize_delay_s = 0.0
        _FakeWebSocketApp.close_after_finalize = False
        t = DeepgramTranscriber(api_key=api_key)
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)
        errors: list[str] = []
        t.start_stream(on_error=errors.append)
        return t, _FakeWebSocketApp.instances[-1], errors

    @staticmethod
    def _fail_on_close_stream(ws, failure) -> None:
        """Replace the server's normal close after CloseStream with `failure(ws)`."""
        send = ws.send

        def send_then_fail(payload, opcode=None):
            if payload == json.dumps({"type": "CloseStream"}):
                ws.closed = True
                failure(ws)
                return
            send(payload, opcode)

        ws.send = send_then_fail

    @staticmethod
    def _reset(ws) -> None:
        ws.on_error(ws, ConnectionResetError("connection reset by peer"))
        ws.on_close(ws, None, None)

    def test_a_silent_stop_with_the_real_event_order_returns_empty_text(
        self, monkeypatch
    ):
        t, _ws, errors = self._open_stream(monkeypatch, finalize_text=None)

        assert t.stop_stream() == ""
        assert errors == []

    def test_a_stop_with_text_and_the_real_event_order_returns_the_text(
        self, monkeypatch
    ):
        t, _ws, errors = self._open_stream(monkeypatch, finalize_text="hello world")

        assert t.stop_stream() == "hello world"
        assert errors == []
        assert t._stream_error is None

    def test_a_going_away_close_during_the_stop_is_not_an_error(self, monkeypatch):
        t, ws, errors = self._open_stream(monkeypatch, finalize_text="")
        self._fail_on_close_stream(ws, lambda w: w.complete_stream(1001))

        assert t.stop_stream() == ""
        assert errors == []

    @pytest.mark.parametrize("code", [1000, 1001])
    def test_a_normal_close_without_final_metadata_preserves_partial_text(
        self, monkeypatch, code
    ):
        t, ws, errors = self._open_stream(monkeypatch, finalize_text="hello world")
        self._fail_on_close_stream(ws, lambda w: w.server_close(code))

        with pytest.raises(IncompleteStreamError, match="Metadata") as raised:
            t.stop_stream()

        assert raised.value.partial_text == "hello world"
        assert not errors

    def test_metadata_before_close_stream_does_not_confirm_a_silent_stop(
        self, monkeypatch
    ):
        t, ws, errors = self._open_stream(monkeypatch, finalize_text=None)
        ws.on_message(ws, json.dumps({"type": "Metadata", "request_id": "earlier"}))
        self._fail_on_close_stream(ws, lambda w: w.server_close(1000))

        with pytest.raises(TranscriptionError, match="Metadata") as raised:
            t.stop_stream()

        assert not isinstance(raised.value, IncompleteStreamError)
        assert not errors

    def test_a_connection_reset_during_the_stop_without_text_raises(self, monkeypatch):
        t, ws, _errors = self._open_stream(monkeypatch, finalize_text="")
        self._fail_on_close_stream(ws, self._reset)

        with pytest.raises(TranscriptionError, match="connection reset by peer"):
            t.stop_stream()

    def test_a_connection_reset_during_the_stop_preserves_partial_text(
        self, monkeypatch
    ):
        t, ws, _errors = self._open_stream(monkeypatch, finalize_text="hello world")
        self._fail_on_close_stream(ws, self._reset)

        with pytest.raises(
            IncompleteStreamError, match="connection reset by peer"
        ) as raised:
            t.stop_stream()
        assert raised.value.partial_text == "hello world"

    def test_a_missing_close_acknowledgment_preserves_partial_text(self, monkeypatch):
        t, ws, _errors = self._open_stream(monkeypatch, finalize_text="hello world")
        monkeypatch.setattr(deepgram_provider, "_STREAM_SERVER_CLOSE_TIMEOUT_S", 0.05)
        send = ws.send

        def no_close_reply(payload, opcode=None):
            if payload != json.dumps({"type": "CloseStream"}):
                send(payload, opcode)

        ws.send = no_close_reply
        with pytest.raises(IncompleteStreamError, match="closing the stream") as raised:
            t.stop_stream()
        assert raised.value.partial_text == "hello world"

    def test_an_abnormal_close_during_the_stop_without_text_raises(self, monkeypatch):
        t, ws, _errors = self._open_stream(monkeypatch, finalize_text="")
        self._fail_on_close_stream(ws, lambda w: w.server_close(1011, "internal error"))

        with pytest.raises(
            TranscriptionError,
            match=r"closed by the service \(code 1011: internal error\)",
        ):
            t.stop_stream()

    def test_an_abnormal_close_during_the_stop_preserves_partial_text(
        self, monkeypatch
    ):
        t, ws, _errors = self._open_stream(monkeypatch, finalize_text="hello world")
        self._fail_on_close_stream(ws, lambda w: w.server_close(1011, "internal error"))

        with pytest.raises(IncompleteStreamError, match="internal error") as raised:
            t.stop_stream()
        assert raised.value.partial_text == "hello world"

    def test_a_normal_close_mid_dictation_is_reported_once_as_a_service_close(
        self, monkeypatch
    ):
        t, ws, errors = self._open_stream(monkeypatch, finalize_text=None)

        ws.server_close(1000)

        assert errors == [
            "Deepgram streaming failed: the connection was closed by the service (code 1000)"
        ]
        t.abort_stream()

    def test_an_abnormal_close_mid_dictation_is_reported_once_with_its_reason(
        self, monkeypatch
    ):
        t, ws, errors = self._open_stream(monkeypatch, finalize_text=None)

        ws.server_close(1011, "internal error")

        expected = (
            "Deepgram streaming failed: the connection was closed by the service "
            "(code 1011: internal error)"
        )
        assert errors == [expected]
        t.abort_stream()

    def test_the_reason_of_a_service_close_is_scrubbed_before_it_is_cut(
        self, monkeypatch
    ):
        key = "dg-secret-key-0123456789"
        t, ws, errors = self._open_stream(monkeypatch, finalize_text=None, api_key=key)

        ws.server_close(1008, "x" * 90 + key)

        assert len(errors) == 1
        assert key not in errors[0]
        assert key[:12] not in errors[0]
        t.abort_stream()

    def test_stop_stream_waits_briefly_for_finalize_message(self, monkeypatch):
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = json.dumps(
            {
                "channel": {"alternatives": [{"transcript": "hello world"}]},
                "is_final": True,
            }
        )
        _FakeWebSocketApp.finalize_delay_s = 0.05
        _FakeWebSocketApp.close_after_finalize = False
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        t.start_stream()
        ws = _FakeWebSocketApp.instances[-1]
        ws.on_message(
            ws,
            json.dumps(
                {
                    "channel": {"alternatives": [{"transcript": "hello"}]},
                    "is_final": False,
                }
            ),
        )

        final = t.stop_stream()

        assert final == "hello world"
        _FakeWebSocketApp.finalize_message = None
        _FakeWebSocketApp.finalize_delay_s = 0.0
        _FakeWebSocketApp.close_after_finalize = False

    def test_stale_websocket_callbacks_cannot_mutate_new_session(self, monkeypatch):
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        old_partials: list[str] = []
        old_errors: list[str] = []
        t.start_stream(on_partial=old_partials.append, on_error=old_errors.append)
        old_ws = _FakeWebSocketApp.instances[-1]
        t.abort_stream()

        new_partials: list[str] = []
        new_errors: list[str] = []
        t.start_stream(on_partial=new_partials.append, on_error=new_errors.append)
        new_ws = _FakeWebSocketApp.instances[-1]

        old_ws.on_message(
            old_ws,
            json.dumps(
                {
                    "channel": {"alternatives": [{"transcript": "stale"}]},
                    "is_final": True,
                }
            ),
        )
        old_ws.on_error(old_ws, RuntimeError("stale error"))
        old_ws.on_close(old_ws, 1006, "late close")

        assert new_partials == []
        assert new_errors == []
        assert t._stream_state == "active"
        new_ws.on_message(
            new_ws,
            json.dumps(
                {
                    "channel": {"alternatives": [{"transcript": "current"}]},
                    "is_final": True,
                }
            ),
        )
        assert t.stop_stream() == "current"

    def test_a_stop_that_raises_still_frees_the_provider(self, monkeypatch):
        """Everything between `retiring` and the reset is network work.

        Draining the sender, two control frames and closing the socket each
        spawn a short-lived thread, so `Thread.start()` alone can raise. A
        raise there skipped the reset and left the state at `retiring`, and
        `start_stream` refuses anything that is not `idle` -- so every later
        dictation failed with "Streaming session already active" for the life
        of the app, with the remote socket still open and billed.
        """
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        _FakeWebSocketApp.finalize_delay_s = 0.0
        _FakeWebSocketApp.close_after_finalize = False
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)
        t.start_stream()

        def _cannot_start_a_thread(*_args, **_kwargs):
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(t, "_drain_stream_sender", _cannot_start_a_thread)

        with pytest.raises(RuntimeError, match="new thread"):
            t.stop_stream()

        assert t._stream_state == "idle", (
            "the provider was left retiring and refuses every later dictation"
        )
        t.start_stream()
        t.abort_stream()

    def test_an_abort_that_raises_still_frees_the_provider(self, monkeypatch):
        """The abort path marks `retiring` too, and had the same gap."""
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        _FakeWebSocketApp.finalize_delay_s = 0.0
        _FakeWebSocketApp.close_after_finalize = False
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)
        t.start_stream()

        def _cannot_start_a_thread(*_args, **_kwargs):
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(t, "_close_streaming_socket", _cannot_start_a_thread)

        with pytest.raises(RuntimeError, match="new thread"):
            t.abort_stream()

        assert t._stream_state == "idle"
        t.start_stream()
        monkeypatch.undo()
        t.abort_stream()

    def test_a_stop_during_the_handshake_retires_the_session(self):
        """Refusing the stop is not enough; the session has to be retired.

        `stop_stream` raised for a session still in `starting` and changed
        nothing else, so `start_stream` came back, found the state unchanged
        and published the session as active with nobody owning it -- after
        which every later dictation is refused with "Streaming session
        already active" and the socket stays open and billed. The readiness
        check computes `ready` from `self._stream_state == "starting"`, so
        moving it to `retiring` is what sends the handshake down its own
        teardown path instead.

        The end-to-end version of this, with a real barrier in the handshake,
        is in the AssemblyAI suite; here the state is set directly because
        this provider's handshake cannot be paused from outside.
        """
        t = DeepgramTranscriber(api_key="key")
        partials: list[str] = []
        errors: list[str] = []
        t._stream_state = "starting"
        t._stream_ws = object()
        t._stream_thread = object()
        t._stream_on_partial = partials.append
        t._stream_on_error = errors.append

        with pytest.raises(TranscriptionError, match="not active"):
            t.stop_stream()

        assert t._stream_state == "retiring", (
            "the handshake will publish this session as active and nobody will own it"
        )
        assert t._stream_on_partial is None
        assert t._stream_on_error is None

    def test_audio_queue_saturation_fails_without_blocking(self, monkeypatch):
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        send_started = threading.Event()
        release_send = threading.Event()
        _FakeWebSocketApp.binary_send_started = send_started
        _FakeWebSocketApp.release_binary_send = release_send
        monkeypatch.setattr(
            "stt_app.transcriber.deepgram_provider._STREAM_AUDIO_QUEUE_MAX_CHUNKS",
            1,
        )
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        try:
            t.start_stream()
            t.push_audio_chunk(b"first")
            assert send_started.wait(timeout=1.0)
            t.push_audio_chunk(b"second")

            started = time.monotonic()
            with pytest.raises(TranscriptionError, match="queue is full"):
                t.push_audio_chunk(b"third")
            assert time.monotonic() - started < 0.1
        finally:
            release_send.set()
            t.abort_stream()
            _FakeWebSocketApp.binary_send_started = None
            _FakeWebSocketApp.release_binary_send = None

    def test_a_capture_buffers_worth_of_burst_fits_the_queue(self, monkeypatch):
        """A callback thread that was starved delivers what PortAudio buffered
        meanwhile -- up to `AUDIO_INPUT_BUFFER_S` -- as one burst of
        `put_nowait` calls on the PortAudio thread, far too fast for the
        sender to be scheduled (the preconnect flush measured 45 us for 33
        pushes). A queue smaller than that burst failed a healthy stream
        exactly when the audio it was about to send had just been saved."""
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        send_started = threading.Event()
        release_send = threading.Event()
        _FakeWebSocketApp.binary_send_started = send_started
        _FakeWebSocketApp.release_binary_send = release_send
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)
        burst = math.ceil(AUDIO_INPUT_BUFFER_S * 1000 / AUDIO_BLOCK_DURATION_MS)

        try:
            t.start_stream()
            t.push_audio_chunk(b"first")
            assert send_started.wait(timeout=1.0)  # the sender is busy from here
            for index in range(burst):
                t.push_audio_chunk(b"block %d" % index)
        finally:
            release_send.set()
            t.abort_stream()
            _FakeWebSocketApp.binary_send_started = None
            _FakeWebSocketApp.release_binary_send = None

    def test_a_blocking_push_waits_for_the_sender_to_drain(self, monkeypatch):
        """The preconnect flush may block; the PortAudio callback may not.

        `_flush_preconnect_buffer` runs on the connect worker thread and hands
        over whatever piled up during the handshake -- up to 62.5 s of audio
        against a 32-chunk (3.2 s) queue, which it burst through in about
        45 us, far too fast for the sender thread to be scheduled at all. So
        the bound is not a pacing problem to be tuned: the flush has to wait
        for room, which its thread is allowed to do.
        """
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        send_started = threading.Event()
        release_send = threading.Event()
        _FakeWebSocketApp.binary_send_started = send_started
        _FakeWebSocketApp.release_binary_send = release_send
        monkeypatch.setattr(
            "stt_app.transcriber.deepgram_provider._STREAM_AUDIO_QUEUE_MAX_CHUNKS",
            1,
        )
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        try:
            t.start_stream()
            ws = _FakeWebSocketApp.instances[-1]
            t.push_audio_chunk(b"first")
            assert send_started.wait(timeout=1.0)
            t.push_audio_chunk(b"second")  # the queue is full from here on

            pushed: list[object] = []

            def _blocking_push():
                try:
                    t.push_audio_chunk(b"third", block_timeout_s=5.0)
                    pushed.append(True)
                except BaseException as exc:  # pragma: no cover - failure path
                    pushed.append(exc)

            pusher = threading.Thread(target=_blocking_push)
            pusher.start()
            time.sleep(0.05)
            assert pushed == [], "the push did not wait for room"

            release_send.set()
            pusher.join(timeout=5.0)

            assert not pusher.is_alive()
            assert pushed == [True], f"the blocking push failed: {pushed}"
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and len(ws.send_calls) < 3:
                time.sleep(0.01)
            assert [payload for payload, _opcode in ws.send_calls] == [
                b"first",
                b"second",
                b"third",
            ]
        finally:
            release_send.set()
            t.abort_stream()
            _FakeWebSocketApp.binary_send_started = None
            _FakeWebSocketApp.release_binary_send = None

    def test_a_blocking_push_still_fails_when_the_drain_never_comes(self, monkeypatch):
        """A stalled sender still fails the stream; it only takes longer.

        Waiting forever would hang the connect worker, and with it the
        finalize that joins it. The timeout turns "the connection cannot keep
        up" back into the same error saturation raises today.
        """
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        send_started = threading.Event()
        release_send = threading.Event()
        _FakeWebSocketApp.binary_send_started = send_started
        _FakeWebSocketApp.release_binary_send = release_send
        monkeypatch.setattr(
            "stt_app.transcriber.deepgram_provider._STREAM_AUDIO_QUEUE_MAX_CHUNKS",
            1,
        )
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        try:
            t.start_stream()
            t.push_audio_chunk(b"first")
            assert send_started.wait(timeout=1.0)
            t.push_audio_chunk(b"second")

            started = time.monotonic()
            with pytest.raises(TranscriptionError, match="queue is full"):
                t.push_audio_chunk(b"third", block_timeout_s=0.2)
            waited = time.monotonic() - started
            assert waited >= 0.2, f"it gave up after {waited:.3f}s without waiting"
            assert waited < 3.0, f"it waited {waited:.3f}s, far past the timeout"
        finally:
            release_send.set()
            t.abort_stream()
            _FakeWebSocketApp.binary_send_started = None
            _FakeWebSocketApp.release_binary_send = None

    def test_a_blocking_push_does_not_hold_the_stream_lock(self, monkeypatch):
        """`abort_stream` must not queue behind a five-second wait for room.

        `push_audio_chunk` reads the session state under `_stream_lock`, and
        so do `stop_stream` and `abort_stream`. Waiting for queue room inside
        that hold would freeze every one of them for the whole timeout -- and
        `_on_stream_runtime_failed` reaches `abort_stream` on the Qt thread,
        so the freeze would be the UI's.
        """
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        send_started = threading.Event()
        release_send = threading.Event()
        _FakeWebSocketApp.binary_send_started = send_started
        _FakeWebSocketApp.release_binary_send = release_send
        monkeypatch.setattr(
            "stt_app.transcriber.deepgram_provider._STREAM_AUDIO_QUEUE_MAX_CHUNKS",
            1,
        )
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        pusher = None
        try:
            t.start_stream()
            t.push_audio_chunk(b"first")
            assert send_started.wait(timeout=1.0)
            t.push_audio_chunk(b"second")

            pusher = threading.Thread(
                target=lambda: t.push_audio_chunk(b"third", block_timeout_s=5.0),
                daemon=True,
            )
            pusher.start()
            time.sleep(0.05)

            started = time.monotonic()
            with t._stream_lock:
                waited = time.monotonic() - started
            assert waited < 1.0, (
                f"the stream lock was held for {waited:.3f}s by a blocking push"
            )
        finally:
            release_send.set()
            if pusher is not None:
                pusher.join(timeout=5.1)
            t.abort_stream()
            _FakeWebSocketApp.binary_send_started = None
            _FakeWebSocketApp.release_binary_send = None

    def test_stop_waits_for_audio_sender_before_finalize_and_close(self, monkeypatch):
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = json.dumps({"from_finalize": True})
        send_started = threading.Event()
        release_send = threading.Event()
        _FakeWebSocketApp.binary_send_started = send_started
        _FakeWebSocketApp.release_binary_send = release_send
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)
        result: list[str] = []

        try:
            t.start_stream()
            ws = _FakeWebSocketApp.instances[-1]
            t.push_audio_chunk(b"audio")
            assert send_started.wait(timeout=1.0)

            stopper = threading.Thread(target=lambda: result.append(t.stop_stream()))
            stopper.start()
            time.sleep(0.05)
            assert ws.send_calls == [(b"audio", _FakeABNF.OPCODE_BINARY)]

            release_send.set()
            stopper.join(timeout=2.0)

            assert not stopper.is_alive()
            assert result == [""]
            assert t._stream_finalize_received.is_set()
            assert [payload for payload, _opcode in ws.send_calls] == [
                b"audio",
                json.dumps({"type": "Finalize"}),
                json.dumps({"type": "CloseStream"}),
            ]
        finally:
            release_send.set()
            t.abort_stream()
            _FakeWebSocketApp.binary_send_started = None
            _FakeWebSocketApp.release_binary_send = None
            _FakeWebSocketApp.finalize_message = None


# ---------------------------------------------------------------------------
# Tests: KeepAlive during a gap in the audio
# ---------------------------------------------------------------------------

_KEEPALIVE_FRAME = json.dumps({"type": "KeepAlive"})
_SENTINEL = deepgram_provider._STREAM_SEND_SENTINEL


class _ClockedQueue:
    """The sender's queue with a clock of its own, so a gap costs no real time.

    `arrivals` are `(at_s, item)` pairs in fake seconds. `get(timeout)` answers
    as `queue.Queue.get` does: the item when it arrives within the wait,
    otherwise the whole wait passes on the fake clock and `queue.Empty` is
    raised (after `on_timeout`, a hook for the test to change the world).
    """

    def __init__(self, arrivals, on_timeout=None):
        self.now = 0.0
        self.timeouts_asked: list[float | None] = []
        self._arrivals = list(arrivals)
        self._on_timeout = on_timeout

    def get(self, timeout=None):
        self.timeouts_asked.append(timeout)
        at_s, item = self._arrivals[0]
        if at_s - self.now <= (math.inf if timeout is None else timeout):
            self.now = max(self.now, at_s)
            self._arrivals.pop(0)
            return item
        self.now += timeout
        if self._on_timeout is not None:
            self._on_timeout()
        raise queue.Empty


class _TimedSocket:
    """Notes the fake time of every frame the sender hands to it."""

    def __init__(self, clock: _ClockedQueue):
        self._clock = clock
        self.frames: list[tuple[float, object, object]] = []

    def send(self, payload, opcode=None):
        self.frames.append((self._clock.now, payload, opcode))


def _run_the_sender_to_its_sentinel(
    t, send_queue: _ClockedQueue, on_error=None
) -> _TimedSocket:
    """Run the provider's own sender loop on the test thread.

    `on_error` is the failure callback `start_stream` would have been given.
    """
    ws = _TimedSocket(send_queue)
    with t._stream_lock:
        t._stream_generation = 1
        t._stream_ws = ws
        t._stream_send_queue = send_queue
        t._stream_state = "active"
        t._stream_on_error = on_error
    t._stream_send_worker(1, ws, send_queue, threading.Event(), _FakeWebSocketModule)
    return ws


def _cap_error(cap_s: float) -> str:
    """What the user reads when one gap in the audio reaches the cap: the
    provider's usual "failed:" prefix, then the cause the app itself knows. The
    number is the cap in whole seconds, read from the constant."""
    return (
        "Deepgram streaming failed: The microphone delivered no audio for more "
        f"than {int(cap_s)} seconds, so the stream was ended."
    )


# The real cap, 30 s at the time of writing: the capture's buffer plus 10 s.
_CAP_ERROR = _cap_error(AUDIO_INPUT_BUFFER_S + 10.0)

# The shortened cap of the real-thread tests. Its message says "0 seconds",
# which is what a derived number does with 0.12.
_SHORT_GAP_CAP_S = 0.12
_SHORT_GAP_CAP_ERROR = _cap_error(_SHORT_GAP_CAP_S)


@contextlib.contextmanager
def _a_short_gap_after_the_first_block(monkeypatch):
    """A gap of three 50 ms waits after the first audio block, with a cap of
    `_SHORT_GAP_CAP_S` (120 ms): two KeepAlives, then the end (0.12 is no
    multiple of 0.05, so no float tie decides it). Yields `begin_the_gap`, to
    be called once the
    block has been pushed: it waits until the sender is inside that block's
    send, shortens the interval, and lets the send finish, so the sender reads
    the short interval for its first wait however late the test thread is
    (the first wait is 30 s long, so no idle frame can precede the block)."""
    send_started = threading.Event()
    release_send = threading.Event()
    _FakeWebSocketApp.binary_send_started = send_started
    _FakeWebSocketApp.release_binary_send = release_send
    monkeypatch.setattr(deepgram_provider, "_STREAM_KEEPALIVE_INTERVAL_S", 30.0)
    monkeypatch.setattr(
        deepgram_provider, "_STREAM_KEEPALIVE_MAX_GAP_S", _SHORT_GAP_CAP_S
    )

    def begin_the_gap() -> None:
        assert send_started.wait(timeout=2.0)
        monkeypatch.setattr(deepgram_provider, "_STREAM_KEEPALIVE_INTERVAL_S", 0.05)
        release_send.set()

    try:
        yield begin_the_gap
    finally:
        release_send.set()
        _FakeWebSocketApp.binary_send_started = None
        _FakeWebSocketApp.release_binary_send = None


def _open_a_stream_and_send_one_block_before_a_gap(monkeypatch, t, on_error):
    """Open a session on the fake socket, send one audio block, then let the
    short gap of `_a_short_gap_after_the_first_block` run. Returns the socket
    and the sender thread."""
    _FakeWebSocketApp.instances = []
    monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)
    with _a_short_gap_after_the_first_block(monkeypatch) as begin_the_gap:
        t.start_stream(on_error=on_error)
        ws = _FakeWebSocketApp.instances[-1]
        send_thread = t._stream_send_thread
        t.push_audio_chunk(b"audio")
        begin_the_gap()
    return ws, send_thread


class TestDeepgramKeepAlive:
    """Deepgram closes a stream that gets neither audio nor `KeepAlive` for 10 s.

    Sources (developers.deepgram.com, read 2026-10-17): "Audio Keep Alive"
    -- "Send a `KeepAlive` message every 3-5 seconds", a text frame, no reply;
    "STT Troubleshooting WebSocket, NET, and DATA Errors" -- the 1011 close
    codes. The comment above `_STREAM_KEEPALIVE_INTERVAL_S` has the quotations,
    and why a session that has sent no audio yet gets one frame of digital
    silence before its first KeepAlive: the troubleshooting page says a
    KeepAlive "alone will not prevent closure; you must send at least one
    audio message".
    """

    def test_a_gap_before_any_audio_starts_with_one_silence_frame(self, caplog):
        t = DeepgramTranscriber(api_key="key")
        send_queue = _ClockedQueue(
            [(14.1, b"first"), (20.5, b"second"), (20.6, _SENTINEL)]
        )

        with caplog.at_level(logging.INFO):
            ws = _run_the_sender_to_its_sentinel(t, send_queue)

        payloads = [payload for _at, payload, _opcode in ws.frames]
        silence = payloads[0]
        assert isinstance(silence, bytes) and silence and not any(silence)
        assert ws.frames[0][2] == _FakeABNF.OPCODE_BINARY
        # One silence frame, then KeepAlives; once real audio has flowed, a
        # later gap gets KeepAlives only -- silence is never inserted into
        # speech.
        assert payloads[1:] == [
            *[_KEEPALIVE_FRAME] * 3,
            b"first",
            *[_KEEPALIVE_FRAME] * 2,
            b"second",
        ]
        times = [0.0] + [at for at, _payload, _opcode in ws.frames]
        assert max(b - a for a, b in itertools.pairwise(times)) <= 5.0
        announcements = [
            r for r in _deepgram_log_records(caplog) if "silence" in r.getMessage()
        ]
        assert len(announcements) == 1, [r.getMessage() for r in announcements]

    def test_a_gap_is_bridged_for_the_buffer_plus_ten_seconds_then_the_sender_ends_the_stream(
        self, caplog
    ):
        """A microphone that stops delivering mid-dictation must end the
        stream, and the sender does it itself: nothing else in the app notices
        (the capture's watchdog watches only the first block), and waiting for
        Deepgram's close would depend on a vendor window or on a proxy that
        holds the connection open. The pinned numbers are the cap's value and
        its boundary: ten KeepAlives, the end at the eleventh wait, 33 s after
        the last block. The assertions use the capture's buffer plus 10 s, not
        the module's own constant, so a changed constant is caught here, and
        whole multiples of 3.0, which are exact in floating point."""
        t = DeepgramTranscriber(api_key="key")
        send_queue = _ClockedQueue([(0.1, b"before"), (300.0, _SENTINEL)])
        errors: list[str] = []

        with caplog.at_level(logging.INFO):
            ws = _run_the_sender_to_its_sentinel(t, send_queue, on_error=errors.append)

        interval_s = deepgram_provider._STREAM_KEEPALIVE_INTERVAL_S
        payloads = [payload for _at, payload, _opcode in ws.frames]
        assert payloads == [b"before", *[_KEEPALIVE_FRAME] * 10], (
            "the gap was not bridged for exactly ten KeepAlives"
        )
        bridged_s = payloads.count(_KEEPALIVE_FRAME) * interval_s
        # The first get returned the audio; every later one ran out.
        silent_s = (len(send_queue.timeouts_asked) - 1) * interval_s
        # At least the capture's buffer: a gap that short can be a starved
        # callback thread whose audio is still on its way. At most the buffer
        # plus the margin; the end comes at the first wait past that.
        assert AUDIO_INPUT_BUFFER_S <= bridged_s <= AUDIO_INPUT_BUFFER_S + 10.0
        assert silent_s > AUDIO_INPUT_BUFFER_S + 10.0
        assert silent_s - interval_s <= AUDIO_INPUT_BUFFER_S + 10.0
        # Reported once, with the cause the app knows; the sender then stopped
        # (the sentinel was never read).
        assert errors == [_CAP_ERROR]
        assert isinstance(t._stream_error, TranscriptionError)
        warnings = [
            r for r in _deepgram_log_records(caplog) if r.levelno == logging.WARNING
        ]
        assert len(warnings) == 1, [r.getMessage() for r in warnings]
        assert "microphone" in warnings[0].getMessage()

    def test_real_audio_restarts_the_count_of_a_gap(self):
        """The cap is per gap: the count of empty waits restarts at every real
        audio block. Two gaps of seven waits (21 s each, inside the 30 s cap)
        are 14 empty waits in all; without the restart the second gap would
        reach the cap at its fourth wait, the 11th in total, and end a stream
        whose microphone had delivered audio in between. The arrivals sit well
        inside their waits (no tie at a wait's edge): block at 0.1 s, the next
        after 7 waits (22.5 s), the next after 7 more (45.0 s)."""
        t = DeepgramTranscriber(api_key="key")
        send_queue = _ClockedQueue(
            [(0.1, b"a"), (22.5, b"b"), (45.0, b"c"), (46.0, _SENTINEL)]
        )
        errors: list[str] = []

        ws = _run_the_sender_to_its_sentinel(t, send_queue, on_error=errors.append)

        assert [payload for _at, payload, _opcode in ws.frames] == [
            b"a",
            *[_KEEPALIVE_FRAME] * 7,
            b"b",
            *[_KEEPALIVE_FRAME] * 7,
            b"c",
        ]
        assert errors == []
        assert t._stream_error is None
        # The sender went on to the sentinel: 3 blocks, 14 empty waits, the sentinel.
        assert len(send_queue.timeouts_asked) == 3 + 14 + 1

    def test_a_capped_gap_reports_once_and_a_closing_socket_adds_nothing(
        self, monkeypatch
    ):
        """On real threads: the cap's report is the only one, whatever the socket
        does after it -- Deepgram's own close, or the abort that the controller's
        failure handling runs."""
        t = DeepgramTranscriber(api_key="key")
        errors: list[str] = []

        try:
            ws, send_thread = _open_a_stream_and_send_one_block_before_a_gap(
                monkeypatch, t, errors.append
            )
            _wait_for(lambda: errors)
            _wait_for(lambda: not send_thread.is_alive())
            assert [payload for payload, _opcode in ws.send_calls] == [
                b"audio",
                _KEEPALIVE_FRAME,
                _KEEPALIVE_FRAME,
            ]

            ws.server_close()  # the server's close arrives after the sender gave up

            assert errors == [_SHORT_GAP_CAP_ERROR]
        finally:
            t.abort_stream()
        assert errors == [_SHORT_GAP_CAP_ERROR]

    def test_a_stop_after_the_cap_neither_hangs_nor_loses_the_cause(self, monkeypatch):
        """The sender is gone when the stop arrives. The stop must notice that
        at once -- `_drain_stream_sender` waits up to its 2 s drain timeout for a
        sender that is still alive, so a bound of 1 s tells the two apart -- and
        must send neither `Finalize` nor `CloseStream`: after a failed drain
        the socket is closed instead, so no control frame follows audio that
        never reached the server."""
        t = DeepgramTranscriber(api_key="key")
        errors: list[str] = []
        outcome: list[TranscriptionError | str] = []

        def stop() -> None:
            try:
                outcome.append(t.stop_stream())
            except TranscriptionError as exc:
                outcome.append(exc)

        try:
            ws, send_thread = _open_a_stream_and_send_one_block_before_a_gap(
                monkeypatch, t, errors.append
            )
            _wait_for(lambda: errors)
            _wait_for(lambda: not send_thread.is_alive())

            stopper = threading.Thread(target=stop)
            stopper.start()
            stopper.join(timeout=1.0)

            # Read first: a stop that went on to finalize also runs long.
            assert [payload for payload, _opcode in ws.send_calls] == [
                b"audio",
                _KEEPALIVE_FRAME,
                _KEEPALIVE_FRAME,
            ], "a control frame followed the sender's last frame"
            assert not stopper.is_alive(), (
                "the stop waited for the sender that had ended"
            )
        finally:
            t.abort_stream()
        assert len(outcome) == 1
        assert isinstance(outcome[0], TranscriptionError)
        assert str(outcome[0]) == _SHORT_GAP_CAP_ERROR
        assert errors == [_SHORT_GAP_CAP_ERROR], (
            "the stop reported the failure a second time"
        )

    def test_a_cap_that_lands_during_a_stop_is_recorded_but_not_reported(self):
        """`stop_stream` clears the failure callback first, because the close it
        provokes is not a failure; a cap that fires after that point must find
        no callback to report to and leave the cause for the stop to raise."""
        t = DeepgramTranscriber(api_key="key")
        errors: list[str] = []
        waits: list[None] = []

        def the_stop_begins_at_the_capped_wait() -> None:
            waits.append(None)
            if len(waits) == 11:
                # The first thing `stop_stream` does, under the lock.
                with t._stream_lock:
                    t._stream_state = "retiring"
                    t._stream_on_error = None

        send_queue = _ClockedQueue(
            [(0.1, b"before"), (300.0, _SENTINEL)],
            on_timeout=the_stop_begins_at_the_capped_wait,
        )

        ws = _run_the_sender_to_its_sentinel(t, send_queue, on_error=errors.append)

        assert len(waits) == 11, "the cap did not end the sender at the eleventh wait"
        assert [payload for _at, payload, _opcode in ws.frames] == [
            b"before",
            *[_KEEPALIVE_FRAME] * 10,
        ]
        assert errors == []
        assert isinstance(t._stream_error, TranscriptionError)
        assert str(t._stream_error) == _CAP_ERROR.removeprefix(
            "Deepgram streaming failed: "
        )

    def test_the_silence_frame_is_a_tenth_of_a_second_of_the_streams_format(
        self, monkeypatch
    ):
        """The frame must be audio Deepgram can decode as the stream it opened:
        `encoding`, `sample_rate` and `channels` come from the connection URL,
        not from this test's own idea of them."""
        _FakeWebSocketApp.instances = []
        monkeypatch.setattr(deepgram_provider, "_STREAM_KEEPALIVE_INTERVAL_S", 0.05)
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        try:
            t.start_stream()
            ws = _FakeWebSocketApp.instances[-1]
            params = urllib.parse.parse_qs(urllib.parse.urlparse(ws.url).query)
            _wait_for(lambda: len(ws.send_calls) >= 3)
        finally:
            t.abort_stream()

        assert params["encoding"] == ["linear16"], "2 bytes per sample below"
        samples = round(int(params["sample_rate"][0]) * 0.1)
        expected = bytes(samples * int(params["channels"][0]) * 2)
        assert ws.send_calls[0] == (expected, _FakeABNF.OPCODE_BINARY)
        assert [p for p, _o in ws.send_calls[1:3]] == [_KEEPALIVE_FRAME] * 2

    def test_a_gap_in_the_audio_is_bridged_with_keepalive_frames(self, caplog):
        t = DeepgramTranscriber(api_key="key")
        send_queue = _ClockedQueue(
            [(0.1, b"before"), (14.1, b"after"), (14.2, _SENTINEL)]
        )

        with caplog.at_level(logging.INFO):
            ws = _run_the_sender_to_its_sentinel(t, send_queue)

        assert [payload for _at, payload, _opcode in ws.frames] == [
            b"before",
            *[_KEEPALIVE_FRAME] * 4,
            b"after",
        ]
        for _at, payload, opcode in ws.frames:
            if payload == _KEEPALIVE_FRAME:
                # `ws.send(text)` defaults to a text frame; the page warns that a
                # binary one "may result in incorrect handling".
                assert opcode != _FakeABNF.OPCODE_BINARY
        times = [at for at, _payload, _opcode in ws.frames]
        longest_silence = max(b - a for a, b in itertools.pairwise(times))
        assert longest_silence <= 5.0, (
            f"{longest_silence:.1f} s without a frame; Deepgram recommends one "
            "every 3-5 s and closes the stream at 10 s"
        )
        announcements = [
            r for r in _deepgram_log_records(caplog) if "KeepAlive" in r.getMessage()
        ]
        assert len(announcements) == 1, [r.getMessage() for r in announcements]

    @pytest.mark.parametrize("spacing_s", [0.1, 2.9])
    def test_audio_that_keeps_coming_gets_no_keepalive(self, spacing_s):
        t = DeepgramTranscriber(api_key="key")
        arrivals = [(spacing_s * n, b"audio") for n in range(1, 31)]
        send_queue = _ClockedQueue([*arrivals, (arrivals[-1][0] + 0.1, _SENTINEL)])

        ws = _run_the_sender_to_its_sentinel(t, send_queue)

        assert [payload for _at, payload, _opcode in ws.frames] == [b"audio"] * 30

    def test_a_retired_session_gets_no_further_keepalive(self):
        """A sender that outlives its session (a stop that raised and was
        retired, a drain that timed out) must not keep writing to that socket."""
        t = DeepgramTranscriber(api_key="key")

        waits: list[None] = []

        def retire_on_the_second_wait():
            waits.append(None)
            if len(waits) == 2:
                with t._stream_lock:
                    t._reset_stream_state_locked()

        send_queue = _ClockedQueue(
            [(0.1, b"audio"), (100.0, _SENTINEL)], on_timeout=retire_on_the_second_wait
        )

        ws = _run_the_sender_to_its_sentinel(t, send_queue)

        assert [payload for _at, payload, _opcode in ws.frames] == [
            b"audio",
            _KEEPALIVE_FRAME,
        ]
        assert len(waits) == 2, "the sender went on waiting"

    def test_a_keepalive_never_overlaps_a_binary_send(self, monkeypatch):
        """The sender thread is the only writer: while it is inside a binary
        send, no KeepAlive can start. A timer thread would send one at once."""
        _FakeWebSocketApp.instances = []
        send_started = threading.Event()
        release_send = threading.Event()
        _FakeWebSocketApp.binary_send_started = send_started
        _FakeWebSocketApp.release_binary_send = release_send
        # The first wait is long, so no idle frame can come before the audio
        # however late this thread is; the interval shrinks once the audio is
        # inside the send, and the sender reads it again for its next wait.
        monkeypatch.setattr(deepgram_provider, "_STREAM_KEEPALIVE_INTERVAL_S", 30.0)
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

        try:
            t.start_stream()
            ws = _FakeWebSocketApp.instances[-1]
            t.push_audio_chunk(b"audio")
            assert send_started.wait(timeout=1.0)
            monkeypatch.setattr(deepgram_provider, "_STREAM_KEEPALIVE_INTERVAL_S", 0.05)

            time.sleep(0.3)  # six intervals with the sender stuck in the send
            assert [payload for payload, _opcode in ws.send_calls] == [b"audio"]

            release_send.set()
            _wait_for(lambda: _KEEPALIVE_FRAME in [p for p, _o in ws.send_calls])
        finally:
            release_send.set()
            t.abort_stream()
            _FakeWebSocketApp.binary_send_started = None
            _FakeWebSocketApp.release_binary_send = None

    def test_nothing_follows_the_finalize_and_a_keepalive_in_flight_finishes_first(
        self, monkeypatch
    ):
        """Finalize and CloseStream are sent after the sender barrier; a
        KeepAlive the sender is writing when the stop begins is inside it."""
        _FakeWebSocketApp.instances = []
        _FakeWebSocketApp.finalize_message = None
        audio_in_flight = threading.Event()
        release_audio = threading.Event()
        started = threading.Event()
        release = threading.Event()

        class _SocketHoldingTheAudioAndTheFirstKeepAlive(_FakeWebSocketApp):
            def send(self, payload, opcode=None):
                first = payload == _KEEPALIVE_FRAME and not started.is_set()
                super().send(payload, opcode)
                if payload == b"audio":
                    audio_in_flight.set()
                    assert release_audio.wait(timeout=2.0)
                if first:
                    started.set()
                    assert release.wait(timeout=2.0)

        class _Module(_FakeWebSocketModule):
            WebSocketApp = _SocketHoldingTheAudioAndTheFirstKeepAlive

        # The first wait is long, so no idle frame can come before the audio
        # however late this thread is. The interval shrinks while the audio
        # is held inside the send; the sender reads it for its next wait. A
        # session with audio gets no silence frame, so the first idle frame is
        # the KeepAlive this test holds.
        monkeypatch.setattr(deepgram_provider, "_STREAM_KEEPALIVE_INTERVAL_S", 30.0)
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _Module)

        try:
            t.start_stream()
            ws = _FakeWebSocketApp.instances[-1]
            send_thread = t._stream_send_thread
            t.push_audio_chunk(b"audio")
            assert audio_in_flight.wait(timeout=2.0)
            monkeypatch.setattr(deepgram_provider, "_STREAM_KEEPALIVE_INTERVAL_S", 0.05)
            release_audio.set()
            assert started.wait(timeout=2.0)

            stopper = threading.Thread(target=t.stop_stream)
            stopper.start()
            time.sleep(0.1)
            assert [payload for payload, _opcode in ws.send_calls] == [
                b"audio",
                _KEEPALIVE_FRAME,
            ], "a control frame went out while a KeepAlive was being written"

            release.set()
            stopper.join(timeout=3.0)
            assert not stopper.is_alive()
            assert [payload for payload, _opcode in ws.send_calls] == [
                b"audio",
                _KEEPALIVE_FRAME,
                json.dumps({"type": "Finalize"}),
                json.dumps({"type": "CloseStream"}),
            ]

            time.sleep(0.3)  # six intervals after the close
            assert len(ws.send_calls) == 4
            assert not send_thread.is_alive()
        finally:
            release_audio.set()
            release.set()
            t.abort_stream()

    def test_a_failed_keepalive_fails_the_stream_like_a_failed_audio_send(
        self, monkeypatch
    ):
        _FakeWebSocketApp.instances = []

        class _SocketThatRefusesKeepAlive(_FakeWebSocketApp):
            def send(self, payload, opcode=None):
                if payload == _KEEPALIVE_FRAME:
                    raise ConnectionError("socket gone")
                super().send(payload, opcode)

        class _Module(_FakeWebSocketModule):
            WebSocketApp = _SocketThatRefusesKeepAlive

        monkeypatch.setattr(deepgram_provider, "_STREAM_KEEPALIVE_INTERVAL_S", 0.05)
        t = DeepgramTranscriber(api_key="key")
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _Module)
        errors: list[str] = []

        try:
            t.start_stream(on_error=errors.append)
            send_thread = t._stream_send_thread
            _wait_for(lambda: errors)
            assert errors == ["Deepgram streaming failed: socket gone"]
            _wait_for(lambda: not send_thread.is_alive())
        finally:
            t.abort_stream()


# ---------------------------------------------------------------------------
# Tests: factory routing
# ---------------------------------------------------------------------------


class TestFactoryDeepgram:
    def test_factory_creates_deepgram_transcriber(self):
        """create_transcriber routes engine='deepgram' correctly."""
        from stt_app.settings_store import AppSettings
        from stt_app.transcriber.factory import create_transcriber

        class FakeSecretStore:
            def get_api_key(self, provider):
                if provider == "deepgram":
                    return "test-factory-key"
                return None

        settings = AppSettings(engine="deepgram", language_mode="de")
        t = create_transcriber(settings, secret_store=FakeSecretStore())
        assert isinstance(t, DeepgramTranscriber)
        assert t._api_key == "test-factory-key"
        assert t._language_mode == "de"

    def test_factory_deepgram_no_secret_store(self):
        """create_transcriber with no secret_store gives empty API key."""
        from stt_app.settings_store import AppSettings
        from stt_app.transcriber.factory import create_transcriber

        with pytest.raises(TranscriptionError, match="API key is missing"):
            settings = AppSettings(engine="deepgram")
            create_transcriber(settings, secret_store=None)


# ---------------------------------------------------------------------------
# Tests: settings_store deepgram fields
# ---------------------------------------------------------------------------


class TestSettingsStoreDeepgram:
    def test_has_deepgram_key_default_false(self):
        from stt_app.settings_store import AppSettings

        s = AppSettings()
        assert s.has_deepgram_key is False

    def test_has_deepgram_key_from_dict(self):
        from stt_app.settings_store import AppSettings

        s = AppSettings.from_dict({"has_deepgram_key": True})
        assert s.has_deepgram_key is True

    def test_deepgram_in_valid_engines(self):
        from stt_app.config import VALID_ENGINES

        assert "deepgram" in VALID_ENGINES

    def test_deepgram_engine_validated(self):
        from stt_app.settings_store import AppSettings

        s = AppSettings.from_dict({"engine": "deepgram"})
        assert s.engine == "deepgram"


def _deepgram_log_records(caplog):
    return [
        r for r in caplog.records if r.name == "stt_app.transcriber.deepgram_provider"
    ]


def test_a_deepgram_partial_callback_that_raises_is_logged_once_per_session(
    monkeypatch, caplog
):
    """Same defect as the AssemblyAI one: a broken callback looked like silence."""
    _FakeWebSocketApp.instances = []
    t = DeepgramTranscriber(api_key="key")
    monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

    def _broken(_text):
        raise RuntimeError("the controller slot is gone")

    def _interim(ws, text):
        ws.on_message(
            ws,
            json.dumps(
                {
                    "channel": {"alternatives": [{"transcript": text}]},
                    "is_final": False,
                }
            ),
        )

    with caplog.at_level(logging.DEBUG):
        t.start_stream(on_partial=_broken)
        ws = _FakeWebSocketApp.instances[-1]
        _interim(ws, "hello")
        _interim(ws, "hello world")
        _interim(ws, "hello world again")

        first = _deepgram_log_records(caplog)
        assert len(first) == 1, [r.getMessage() for r in first]
        assert "partial callback failed" in first[0].getMessage()
        assert first[0].exc_info is not None, "the traceback was dropped"

        assert t.stop_stream() == "hello world again"

        t.start_stream(on_partial=_broken)
        _interim(_FakeWebSocketApp.instances[-1], "again")

    assert len(_deepgram_log_records(caplog)) == 2


def test_a_deepgram_message_that_is_not_json_is_logged_once_per_session(
    monkeypatch, caplog
):
    """A frame that will not parse may have carried a transcript.

    Dropping it stays right -- there is nothing to read -- but doing it in
    silence made a protocol change indistinguishable from a quiet microphone.
    """
    _FakeWebSocketApp.instances = []
    t = DeepgramTranscriber(api_key="key")
    monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)

    with caplog.at_level(logging.DEBUG):
        t.start_stream()
        ws = _FakeWebSocketApp.instances[-1]
        ws.on_message(ws, "<html>not json</html>")
        ws.on_message(ws, "<html>still not json</html>")

    records = _deepgram_log_records(caplog)
    assert len(records) == 1, [r.getMessage() for r in records]
    assert "not JSON" in records[0].getMessage()


def test_a_close_thread_that_cannot_start_still_retires_the_session(monkeypatch):
    """The finalize sends control frames on short-lived threads.

    Under thread exhaustion `Thread.start()` raised straight out of the
    finalize, skipping the socket close below it -- so the connection stayed
    open and billed, which is the very thing the try/finally around it was
    added for.
    """
    _FakeWebSocketApp.instances = []
    t = DeepgramTranscriber(api_key="key")
    monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)
    t.start_stream()
    ws = _FakeWebSocketApp.instances[-1]

    real_thread = threading.Thread
    control_threads = {"stt_app_deepgram_finalize", "stt_app_deepgram_closestream"}

    class _RefusingThread(real_thread):
        def start(self):
            if str(self.name) in control_threads:
                raise RuntimeError("can't start new thread")
            return super().start()

    monkeypatch.setattr(threading, "Thread", _RefusingThread)

    # The failure is reported rather than swallowed ...
    with pytest.raises(TranscriptionError, match="can't start new thread"):
        t.stop_stream()

    # ... and the teardown below it still ran.
    assert t._stream_state == "idle", "the session was not retired"
    assert ws.closed is True, "the socket was left open and billed"


def test_a_deepgram_close_thread_that_cannot_start_is_reported(monkeypatch, caplog):
    """Closing inline would block the finalize worker, so it only reports."""
    calls: list[str] = []

    class _Ws:
        def close(self):
            calls.append("close")

    class _RefusingThread(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading, "Thread", _RefusingThread)

    with caplog.at_level(logging.DEBUG):
        DeepgramTranscriber._close_streaming_socket(_Ws())

    assert calls == [], "it closed inline, which can hang the finalize worker"
    assert any(
        "close thread" in r.getMessage() for r in _deepgram_log_records(caplog)
    ), [r.getMessage() for r in _deepgram_log_records(caplog)]


# ---------------------------------------------------------------------------
# Tests: data-residency region (EU endpoint)
# ---------------------------------------------------------------------------


class TestDeepgramRegion:
    """The EU region moves batch, streaming and the connection test.

    Host from Deepgram's own page, read 2026-10-01:
    https://developers.deepgram.com/reference/custom-endpoints
    ("api.eu.deepgram.com"; regional endpoints "use the same API keys").
    """

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_batch_goes_to_the_eu_host(self, mock_urlopen):
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("ok"))
        t = DeepgramTranscriber(api_key="key", region="eu")
        assert t.transcribe_batch(b"RIFF....WAVE") == "ok"
        url = mock_urlopen.call_args[0][0].full_url
        assert url.startswith("https://api.eu.deepgram.com/v1/listen?"), url

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_batch_keeps_the_default_host(self, mock_urlopen):
        mock_urlopen.return_value = _make_fake_response(_deepgram_response("ok"))
        DeepgramTranscriber(api_key="key").transcribe_batch(b"RIFF....WAVE")
        url = mock_urlopen.call_args[0][0].full_url
        assert url.startswith("https://api.deepgram.com/v1/listen?"), url

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_the_connection_test_asks_the_eu_host(self, mock_urlopen):
        mock_urlopen.return_value = _make_fake_response({"projects": []})
        DeepgramTranscriber(api_key="key", region="eu").test_connection()
        url = mock_urlopen.call_args[0][0].full_url
        assert url == "https://api.eu.deepgram.com/v1/projects"

    def test_the_default_region_is_the_global_endpoint(self):
        """Deepgram calls `api.deepgram.com` "the default global endpoint"
        and documents no US guarantee for it (custom-endpoints page,
        2026-10-01), so the default is not labelled US."""
        from stt_app.config import DEEPGRAM_API_HOSTS, DEFAULT_DEEPGRAM_REGION

        assert DEFAULT_DEEPGRAM_REGION == "global"
        assert DEEPGRAM_API_HOSTS == {
            "global": "api.deepgram.com",
            "eu": "api.eu.deepgram.com",
        }

    @patch("stt_app.transcriber.deepgram_provider.open_request")
    def test_an_unknown_region_falls_back_to_the_default_host(self, mock_urlopen):
        mock_urlopen.return_value = _make_fake_response({"projects": []})
        DeepgramTranscriber(api_key="key", region="EU-west-9").test_connection()
        url = mock_urlopen.call_args[0][0].full_url
        assert url == "https://api.deepgram.com/v1/projects"

    @pytest.mark.parametrize(
        ("region", "prefix"),
        [
            ("eu", "wss://api.eu.deepgram.com/v1/listen?"),
            ("global", "wss://api.deepgram.com/v1/listen?"),
        ],
    )
    def test_streaming_connects_to_the_region_host(self, monkeypatch, region, prefix):
        _FakeWebSocketApp.instances = []
        t = DeepgramTranscriber(api_key="key", region=region)
        monkeypatch.setattr(t, "_get_websocket_module", lambda: _FakeWebSocketModule)
        t.start_stream()
        try:
            assert _FakeWebSocketApp.instances[-1].url.startswith(prefix)
        finally:
            t.abort_stream()
