"""Use HTTPX's cancellable transport behind a synchronous provider SDK."""

from __future__ import annotations

import asyncio
import socket
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    import ssl


_DNS_SLOTS = threading.BoundedSemaphore(16)


class _ProviderEventLoop(asyncio.SelectorEventLoop):
    async def getaddrinfo(self, *args, **kwargs):
        # A canceled Executor future cannot interrupt the OS resolver, and
        # asyncio.Runner would still join its non-daemon worker during exit.
        # Only resolution uses this worker. It never sees the API key or audio.
        while not _DNS_SLOTS.acquire(blocking=False):
            await asyncio.sleep(0.05)
        pending: Future = Future()

        def resolve() -> None:
            try:
                if pending.set_running_or_notify_cancel():
                    pending.set_result(socket.getaddrinfo(*args, **kwargs))
            except BaseException as exc:
                pending.set_exception(exc)
            finally:
                _DNS_SLOTS.release()

        try:
            threading.Thread(
                target=resolve, name="stt_app_sdk_dns", daemon=True
            ).start()
        except BaseException:
            _DNS_SLOTS.release()
            raise
        return await asyncio.wrap_future(pending)


class _AsyncUpload(httpx.AsyncByteStream):
    def __init__(
        self,
        request: httpx.Request,
        check_upload_canceled: Callable[[httpx.Request], None] | None,
    ) -> None:
        self._request = request
        self._check_upload_canceled = check_upload_canceled

    async def __aiter__(self):
        check_upload_canceled = self._check_upload_canceled
        for chunk in self._request.stream:
            if chunk and check_upload_canceled is not None:
                # HTTPX starts iterating the body after connection setup and
                # headers. Let an upload that has started finish as before.
                check_upload_canceled(self._request)
                check_upload_canceled = None
            yield chunk


class SDKDeadlineTransport(httpx.BaseTransport):
    """Keep HTTPX's proxy, TLS and request encoding and bound the whole exchange."""

    def __init__(
        self,
        provider_name: str,
        *,
        verify: ssl.SSLContext | bool,
        default_timeout: float,
        check_upload_canceled: Callable[[httpx.Request], None] | None = None,
    ) -> None:
        self._provider_name = provider_name
        self._verify = verify
        self._default_timeout = default_timeout
        self._check_upload_canceled = check_upload_canceled

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        timeout = request.extensions.get("timeout", {}).get("read")
        if timeout is None:
            timeout = self._default_timeout
        try:
            with asyncio.Runner(loop_factory=_ProviderEventLoop) as runner:
                return runner.run(self._exchange(request, timeout))
        except TimeoutError as exc:
            raise httpx.ReadTimeout(
                f"{self._provider_name} request timed out after {timeout:g} seconds.",
                request=request,
            ) from exc

    async def _exchange(self, request: httpx.Request, timeout: float) -> httpx.Response:
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(follow_redirects=False, verify=self._verify) as client,
        ):
            outgoing = httpx.Request(
                request.method,
                request.url,
                headers=request.headers.raw,
                stream=_AsyncUpload(request, self._check_upload_canceled),
                extensions=request.extensions,
            )
            response = await client.send(outgoing, stream=True)
            try:
                # The synchronous HTTPX response owns the original HTTP body
                # and performs content decoding once, as in the default SDK.
                body = b"".join([chunk async for chunk in response.aiter_raw()])
                return httpx.Response(
                    response.status_code,
                    headers=response.headers.raw,
                    stream=httpx.ByteStream(body),
                    extensions={
                        "http_version": response.http_version.encode("ascii"),
                        "reason_phrase": response.reason_phrase.encode("latin-1"),
                    },
                )
            finally:
                await response.aclose()
