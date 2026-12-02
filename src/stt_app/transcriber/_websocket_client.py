"""Disable redirects for authenticated fixed-host websocket-client sessions."""

from __future__ import annotations

from http import HTTPStatus

from ._http_utils import Redactor
from .base import TranscriptionError


def require_websocket_upgrade(socket) -> None:
    """Reject the initial response if an older client returned it without upgrading."""
    status = socket.getstatus()
    if status != HTTPStatus.SWITCHING_PROTOCOLS:
        socket.shutdown()
        raise TranscriptionError(
            f"WebSocket handshake did not switch protocols (HTTP {status})."
        )


def fixed_host_websocket_app(websocket, url: str, *, header: list[str], **callbacks):
    """Apply the low-level redirect limit to only this app's connection.

    WebSocketApp has no redirect_limit argument. Its header supplier runs
    after the app constructs the socket and before it calls connect. Install
    the limit before returning the provider's headers.
    """

    def prepare_headers() -> list[str]:
        socket = app.sock
        connect = socket.connect

        def connect_without_redirect(target, **options) -> None:
            options["redirect_limit"] = 0
            connect(target, **options)
            require_websocket_upgrade(socket)

        socket.connect = connect_without_redirect
        return header

    app = websocket.WebSocketApp(url, header=prepare_headers, **callbacks)
    return app


def scrub_websocket_error(error, scrub: Redactor) -> None:
    """Remove a reflected key before websocket-client logs its exception."""
    if isinstance(error, Exception):
        detail = str(error)
        scrubbed = scrub(detail)
        if scrubbed != detail:
            # The library uses the same exception in its log after on_error.
            # Keep its type and status/reason attributes for provider handling.
            error.args = (scrubbed,)
