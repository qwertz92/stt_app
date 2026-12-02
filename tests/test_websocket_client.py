"""Offline checks for authenticated fixed-host WebSocket handshake options."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import websocket

from stt_app.transcriber._websocket_client import fixed_host_websocket_app
from stt_app.transcriber.funasr_provider import FunAsrTranscriber


def test_the_real_websocket_app_passes_zero_redirects_to_its_socket(monkeypatch):
    connect = Mock()
    monkeypatch.setattr(websocket.WebSocket, "connect", connect)
    monkeypatch.setattr(websocket.WebSocket, "getstatus", lambda _: 101)
    dispatcher = SimpleNamespace(read=lambda *_: None)
    monkeypatch.setattr(
        websocket.WebSocketApp, "create_dispatcher", lambda *_: dispatcher
    )
    opened = Mock()
    errored = Mock()
    app = fixed_host_websocket_app(
        websocket,
        "wss://example.test/stream",
        header=["Authorization: placeholder"],
        on_open=opened,
        on_error=errored,
    )

    app.run_forever()

    connect.assert_called_once()
    assert connect.call_args.kwargs["redirect_limit"] == 0
    assert connect.call_args.kwargs["header"] == ["Authorization: placeholder"]
    opened.assert_called_once_with(app)
    errored.assert_not_called()


def test_funasr_passes_zero_redirects_to_the_socket():
    socket = SimpleNamespace(getstatus=lambda: 101)
    connect = Mock(return_value=socket)
    transcriber = FunAsrTranscriber(api_key="placeholder")
    transcriber._ws_module = SimpleNamespace(
        create_connection=connect, WebSocket=websocket.WebSocket
    )

    assert transcriber._connect(timeout_s=1) is socket
    assert connect.call_args.kwargs["redirect_limit"] == 0


def test_websocket_error_callbacks_scrub_the_library_log_record(monkeypatch, caplog):
    """websocket-client logs the same exception after the callback returns."""
    from stt_app.transcriber._http_utils import key_redactor
    from stt_app.transcriber._websocket_client import scrub_websocket_error

    key = "test-placeholder-secret"
    error = websocket.WebSocketBadStatusException(
        f"Handshake rejected for {key}", 403, "Forbidden"
    )
    monkeypatch.setattr(websocket.WebSocket, "connect", Mock(side_effect=error))
    app = fixed_host_websocket_app(
        websocket,
        "wss://example.test/stream",
        header=["Authorization: placeholder"],
        on_error=lambda _ws, exc: scrub_websocket_error(exc, key_redactor(key)),
    )

    app.run_forever()

    assert key not in caplog.text
    assert "Handshake rejected" in caplog.text
    assert error.status_code == 403
