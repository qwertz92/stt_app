"""Interrupt a request's own blocking socket operations at a monotonic deadline."""

from __future__ import annotations

import contextlib
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future

# The OS resolver can outlive a canceled wait. Bound the number of such
# workers made by the app so repeated requests cannot accumulate indefinitely.
_CONNECT_SLOTS = threading.BoundedSemaphore(16)
_STOP_POLL_INTERVAL_S = 0.05


class SocketDeadline:
    def __init__(
        self,
        timeout_s: float,
        timeout_message: str,
        *,
        stop_requested: Callable[[], bool] | None = None,
    ) -> None:
        self.ends_at = time.monotonic() + timeout_s
        self._message = timeout_message
        self._lock = threading.Lock()
        self._socket: socket.socket | None = None
        self._watchdog: threading.Thread | None = None
        self._finished = threading.Event()
        self._stop_requested = stop_requested

    def remaining(self) -> float:
        remaining = self.ends_at - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(self._message)
        return remaining

    def connect_tcp(
        self, address: tuple[str, int], source_address: tuple[str, int] | None
    ) -> socket.socket:
        """Bound name resolution and TCP setup without sending request bytes."""
        if not _CONNECT_SLOTS.acquire(timeout=self.remaining()):
            raise TimeoutError(self._message)
        pending: Future[socket.socket] = Future()

        def connect() -> None:
            try:
                pending.set_result(
                    socket.create_connection(address, self.remaining(), source_address)
                )
            except BaseException as exc:
                pending.set_exception(exc)
            finally:
                _CONNECT_SLOTS.release()

        def close_late_connection(result: Future[socket.socket]) -> None:
            with contextlib.suppress(Exception):
                result.result().close()

        try:
            threading.Thread(
                target=connect, name="stt_app_tcp_connect", daemon=True
            ).start()
        except BaseException:
            _CONNECT_SLOTS.release()
            raise
        try:
            return pending.result(timeout=self.remaining())
        except TimeoutError:
            pending.add_done_callback(close_late_connection)
            raise TimeoutError(self._message) from None
        except BaseException:
            pending.add_done_callback(close_late_connection)
            raise

    def track(self, connection: socket.socket) -> None:
        """Track the TCP connection even if TLS or a response takes it over."""
        with self._lock:
            if self._finished.is_set():
                raise TimeoutError(self._message)
            self.remaining()
            # Duplicate the raw socket handle, including for SSLSocket, which
            # refuses .dup(). The duplicate can shut down the TCP connection
            # through a blocked buffered read or TLS operation.
            handle = socket.dup(connection.fileno())
            try:
                owned_socket = socket.socket(
                    connection.family, connection.type, connection.proto, fileno=handle
                )
            except BaseException:
                with contextlib.suppress(OSError):
                    socket.close(handle)
                raise
            if self._socket is not None:
                self._socket.close()
            self._socket = owned_socket
            if self._watchdog is None:
                self._watchdog = threading.Thread(
                    target=self._watch, name="stt_app_socket_deadline", daemon=True
                )
                self._watchdog.start()

    def _watch(self) -> None:
        while not self._finished.is_set():
            remaining = self.ends_at - time.monotonic()
            if remaining <= 0 or (
                self._stop_requested is not None and self._stop_requested()
            ):
                self.abort()
                return
            if self._stop_requested is not None:
                remaining = min(remaining, _STOP_POLL_INTERVAL_S)
            self._finished.wait(remaining)

    def abort(self) -> None:
        """Stop the owned connection and refuse any later registration."""
        with self._lock:
            if self._finished.is_set():
                return
            self._finished.set()
            if self._socket is not None:
                with contextlib.suppress(OSError):
                    self._socket.shutdown(socket.SHUT_RDWR)

    def __enter__(self) -> SocketDeadline:
        return self

    def __exit__(self, *_exc_info: object) -> None:
        with self._lock:
            self._finished.set()
            if self._socket is not None:
                self._socket.close()
                self._socket = None
