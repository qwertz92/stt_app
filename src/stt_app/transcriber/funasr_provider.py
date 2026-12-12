"""Alibaba Fun-ASR remote transcription provider (DashScope Model Studio).

Fun-ASR is Alibaba's LLM-based speech-recognition family. Its batch
"recording file recognition" API is asynchronous and requires a publicly
reachable file URL (OSS), which does not fit a local dictation app. The
**real-time WebSocket** API, however, accepts local audio bytes, so this
provider drives that API in a batch fashion: connect, stream the recorded
audio, then collect the final transcript.

Remote, cloud-only. Needs only a DashScope API key (no per-resource endpoint);
the international (Singapore) endpoint is used by default. Note: Fun-ASR does
**not** document German support — its value here is broad coverage of Chinese
(incl. dialects) and East/Southeast-Asian languages. See
docs/funasr-and-fleurs-evaluation.md.

Protocol: DashScope WebSocket (run-task -> task-started -> binary audio ->
finish-task -> result-generated* -> task-finished).
Docs: https://www.alibabacloud.com/help/en/model-studio/real-time-speech-recognition
"""

from __future__ import annotations

import contextlib
import io
import json
import threading
import uuid
import wave
from concurrent.futures import Future, wait
from pathlib import Path

from ..config import (
    AUDIO_SAMPLE_RATE,
    DEFAULT_FUNASR_MODEL,
    DEFAULT_LANGUAGE_MODE,
    FUNASR_BATCH_MAX_WAIT_S,
    FUNASR_LANGUAGE_HINTS,
    FUNASR_WS_URL_INTL,
    language_modes_for_selection,
    remote_model_choice,
)
from ..ssl_utils import create_ssl_context
from ..ssl_utils import is_ssl_error as _is_ssl_error
from ._http_utils import (
    errors_scrubbed,
    format_ssl_error_message,
    key_redactor,
    nested_error_text,
    normalize_transcript_text,
    recovered_text_suffix,
)
from ._socket_deadline import SocketDeadline
from ._websocket_client import require_websocket_upgrade
from .base import (
    AudioInput,
    ITranscriber,
    ProgressReporter,
    StreamingCallback,
    TranscriptionCanceled,
    TranscriptionError,
    mark_model_refusal,
    names_a_typed_model,
    transcription_shutdown_requested,
    typed_model_note,
)

# Send audio in ~256 ms chunks (8192 bytes of 16 kHz mono PCM16).
_AUDIO_CHUNK_BYTES = 8192


class _UnusableFrameBudget:
    """Consecutive frames that carried no event, across `_recv_event` calls.

    The count lived inside `_recv_event` and restarted at zero on every JSON
    object it returned, while `_collect_transcript` discards objects that are
    not transcript events -- so a peer sending `{}` alone, or one `{}` after
    every thousand junk frames, never tripped the bound and spun for the
    whole thirty-minute budget (measured against an instant fake: 921,555
    and 4,101,846 receive calls in 2 s). The reader resets it only when a
    frame was actually consumed as an event.

    Spent only on a frame that has been *classified* as unusable -- by
    `_recv_event` for what is not a JSON object, by the transcript loop for
    an object that is not one of its events and for a `result-generated`
    that changes nothing: no text, and no pending partial for an empty final
    to close. Spent on every frame
    before classification, it consumed the frame that would have reset it:
    exactly `_MAX_UNUSABLE_FRAMES` junk frames followed by a real
    `task-finished` reported the transcription as "1001 frames in a row that
    were not events" (measured).

    What the consecutive count cannot see is a flood of frames that each
    count as an event: documented heartbeat packets (the service saying it
    is alive, counted as events however many arrive), the same partial
    repeated, or a real event every thousand junk frames. `received`
    bounds those by the total this budget has seen
    (`_MAX_FRAMES_PER_REQUEST`), a number no transcription reaches; before
    it only the deadline did, i.e. thirty minutes of a pinned core.
    """

    __slots__ = ("count", "frames")

    def __init__(self) -> None:
        self.count = 0
        self.frames = 0

    def received(self) -> None:
        """Count a frame of any kind: the bound on the request as a whole."""
        self.frames += 1
        if self.frames > _MAX_FRAMES_PER_REQUEST:
            raise _FunAsrInterrupted(
                f"Fun-ASR sent more than {_MAX_FRAMES_PER_REQUEST:,} frames in "
                "one request."
            )

    def spend(self) -> None:
        self.count += 1
        if self.count > _MAX_UNUSABLE_FRAMES:
            raise _FunAsrInterrupted(
                f"Fun-ASR sent {self.count} frames in a row that were not events."
            )

    def reset(self) -> None:
        self.count = 0


class _FunAsrInterrupted(Exception):
    """The stream ended before the service said the task was finished.

    Private to this module: every caller turns it into a `TranscriptionError`
    with its own context, and `_collect_transcript` additionally names the
    text the service had already delivered.
    """


_SHUTDOWN_MESSAGE = "The application is shutting down."
# The OS resolver can outlive a canceled caller. Bound concurrent openings
# and keep those workers daemonized so that a stalled resolver cannot hold exit.
_OPEN_SLOTS = threading.BoundedSemaphore(4)
_OPEN_POLL_S = 0.05


def _request_remaining(deadline: SocketDeadline) -> float:
    if transcription_shutdown_requested():
        raise _FunAsrInterrupted(_SHUTDOWN_MESSAGE)
    return deadline.remaining()


def _close_websocket(ws) -> None:
    try:
        if transcription_shutdown_requested():
            # A socket that just connected may not yet be under the watchdog.
            # During quit, do not wait for the service's closing handshake.
            ws.shutdown()
        else:
            ws.close()
    except Exception:
        pass


# Consecutive frames that are not events (binary, non-JSON, non-object)
# before the receive loop gives up. A real socket blocks in `recv`, so
# the loop cannot spin on its own; a peer that floods unusable frames
# could make it, and the total budget alone would then pin a core and
# the single transcription worker for up to thirty minutes (measured:
# 1.37 million receive calls in 0.31 s against an instant fake). The
# service never sends such frames, so any real flood is a fault.
_MAX_UNUSABLE_FRAMES = 1000
# Every frame one budget sees, usable or not. One `transcribe_batch` builds
# two budgets, one for the `task-started` wait and one for the transcript
# loop, and `test_connection` a third; `_recv_event` returns on the first
# event, so only junk keeps the first and the third looping and the
# consecutive bound above trips them at 1,001 frames. This total is live in
# the transcript loop. The bound above is on *consecutive*
# unusable frames, so a peer that sends the same partial over and over,
# alternates two of them, sends a real final every thousand junk frames or
# sends heartbeats without end resets it for ever and ran to the
# thirty-minute deadline (measured against an instant fake: 0.9-1.3 million
# receive calls in 3 s, i.e. a core and the single transcription worker
# pinned for the whole budget). A thirty-minute recording at ten results a
# second plus a heartbeat a second is 20,000 frames; fifty times that in one
# request is not a service transcribing.
_MAX_FRAMES_PER_REQUEST = 1_000_000
# A vendor's `task-failed` message reaches the overlay; the HTTP providers cap
# an error body at 300 characters for the same reason (`_http_utils`).
_FAILURE_DETAIL_MAX_CHARS = 300
# How much finalized transcript one request may accumulate before it is a
# fault rather than a dictation. The frame bound above cannot cover a flood of
# *usable* `result-generated` frames -- each one is the service saying
# something -- so `finalized` grew for the whole thirty-minute budget
# (measured: 111 MB of Python heap in 2.5 s, ~80 GB extrapolated over the
# budget). A 30-minute recording cannot legitimately reach this: at a fast
# 200 words per minute and 8 characters per word it carries under 50,000
# characters, so the cap is more than forty times what the budget can hold
# and only a peer that is broken or hostile can trip it.
_MAX_TRANSCRIPT_CHARS = 2_000_000


class FunAsrTranscriber(ProgressReporter, ITranscriber):
    """Batch transcription via Alibaba Fun-ASR over the DashScope WebSocket API.

    Parameters
    ----------
    api_key : str
        DashScope API key (Singapore/international region). Required.
    language_mode : str
        ``"auto"`` for multilingual auto-detect, or a supported language code
        (sent as a ``language_hints`` entry).
    model : str
        Fun-ASR realtime model. Defaults to ``fun-asr-realtime``.
    ws_url : str
        DashScope inference WebSocket URL. Defaults to the Singapore endpoint.
    request_timeout_s : int
        Overall socket/read timeout budget.
    """

    def __init__(
        self,
        api_key: str,
        language_mode: str = DEFAULT_LANGUAGE_MODE,
        model: str = DEFAULT_FUNASR_MODEL,
        ws_url: str = FUNASR_WS_URL_INTL,
        request_timeout_s: int = 60,
    ) -> None:
        ProgressReporter.__init__(self)
        if not api_key:
            raise TranscriptionError(
                "Fun-ASR (DashScope) API key is missing. "
                "Enter your key in Settings -> Providers."
            )
        self._api_key = api_key
        self._scrub = key_redactor(api_key)
        # A typed id is kept as typed (docs/agents/remote-providers.md).
        self._model = remote_model_choice("funasr", model)
        self._typed_model_note = typed_model_note("funasr", self._model, "Fun-ASR")
        # Needs self._model, so this must run after it is assigned above.
        self.set_language_mode(language_mode)
        self._ws_url = ws_url or FUNASR_WS_URL_INTL
        self._request_timeout_s = max(5, int(request_timeout_s))
        self._ws_module = None

    def _normalize_language_mode(self, mode: str) -> str:
        normalized = (mode or DEFAULT_LANGUAGE_MODE).strip().lower()
        if normalized not in language_modes_for_selection("funasr", self._model):
            normalized = DEFAULT_LANGUAGE_MODE
        return normalized

    # -- websocket-client lazy import ------------------------------------------

    def _get_websocket_module(self):
        if self._ws_module is not None:
            return self._ws_module
        try:
            import websocket  # type: ignore
        except ImportError as exc:
            raise TranscriptionError(
                "Fun-ASR requires 'websocket-client'. "
                "Install it with: pip install websocket-client"
            ) from exc
        self._ws_module = websocket
        return websocket

    def _connect(self, timeout_s: float):
        websocket = self._get_websocket_module()
        with SocketDeadline(
            timeout_s,
            "Fun-ASR timed out while opening the WebSocket.",
            stop_requested=transcription_shutdown_requested,
        ) as deadline:

            class OpeningWebSocket(websocket.WebSocket):
                @property
                def sock(self):
                    return self._transport

                @sock.setter
                def sock(self, transport):
                    # The pinned SDK assigns sock after its DNS, TCP, proxy,
                    # and TLS setup, just before sending the Upgrade headers.
                    if transport is not None:
                        try:
                            _request_remaining(deadline)
                            deadline.track(transport)
                        except BaseException:
                            with contextlib.suppress(OSError):
                                transport.close()
                            raise
                    self._transport = transport

            pending: Future = Future()

            def open_websocket() -> None:
                try:
                    ssl_ctx = create_ssl_context()
                    ws = websocket.create_connection(
                        self._ws_url,
                        class_=OpeningWebSocket,
                        header=[f"Authorization: bearer {self._api_key}"],
                        timeout=_request_remaining(deadline),
                        sslopt={"context": ssl_ctx} if ssl_ctx is not None else None,
                        redirect_limit=0,
                    )
                    require_websocket_upgrade(ws)
                    pending.set_result(ws)
                except BaseException as exc:
                    pending.set_exception(exc)
                finally:
                    _OPEN_SLOTS.release()

            def close_late_connection(result: Future) -> None:
                with contextlib.suppress(Exception):
                    result.result().shutdown()

            while not _OPEN_SLOTS.acquire(
                timeout=min(_request_remaining(deadline), _OPEN_POLL_S)
            ):
                pass
            try:
                threading.Thread(
                    target=open_websocket, name="stt_app_funasr_open", daemon=True
                ).start()
            except BaseException:
                _OPEN_SLOTS.release()
                raise
            try:
                while True:
                    interval = min(_request_remaining(deadline), _OPEN_POLL_S)
                    if wait((pending,), timeout=interval).done:
                        _request_remaining(deadline)
                        return pending.result()
            except BaseException:
                deadline.abort()
                pending.add_done_callback(close_late_connection)
                raise

    # -- Request building -------------------------------------------------------

    def _funasr_language(self) -> str:
        return FUNASR_LANGUAGE_HINTS.get(self._language_mode, self._language_mode)

    def _run_task_message(self, task_id: str, sample_rate: int) -> str:
        # `heartbeat` is documented on the vendor's Paraformer client-events
        # page as optional, default false ("the connection times out and
        # closes after a period of time" of continuously silent audio) and
        # as supported by Paraformer v2 only; the Fun-ASR real-time page
        # recommends it in two sections that name no model ("set the
        # heartbeat parameter to true. The connection to the server then
        # stays open even when the audio contains no sound for a long
        # time"). The upload below is unpaced, so a pause
        # in the recording is sent in milliseconds; whether the service
        # ignores, honours or rejects the parameter for `fun-asr-realtime`
        # is unverified from here. A rejection would show as a `task-failed`
        # on every request; the CLOSE-frame handling in `_recv_event` bounds
        # the damage if it is ignored.
        parameters: dict = {
            "format": "pcm",
            "sample_rate": int(sample_rate),
            "heartbeat": True,
        }
        if self._language_mode != DEFAULT_LANGUAGE_MODE:
            parameters["language_hints"] = [self._funasr_language()]
        return json.dumps(
            {
                "header": {
                    "action": "run-task",
                    "task_id": task_id,
                    "streaming": "duplex",
                },
                "payload": {
                    "task_group": "audio",
                    "task": "asr",
                    "function": "recognition",
                    "model": self._model,
                    "parameters": parameters,
                    "input": {},
                },
            }
        )

    @staticmethod
    def _finish_task_message(task_id: str) -> str:
        return json.dumps(
            {
                "header": {
                    "action": "finish-task",
                    "task_id": task_id,
                    "streaming": "duplex",
                },
                "payload": {"input": {}},
            }
        )

    @staticmethod
    def _pcm_from_audio(audio_source: AudioInput) -> tuple[bytes, int]:
        """Return ``(pcm16_mono_bytes, sample_rate)`` from a WAV input."""
        if isinstance(audio_source, bytes):
            raw = bytes(audio_source)
        else:
            raw = Path(audio_source).read_bytes()
        try:
            with wave.open(io.BytesIO(raw), "rb") as wav:
                n_channels = wav.getnchannels()
                sampwidth = wav.getsampwidth()
                sample_rate = wav.getframerate()
                frames = wav.readframes(wav.getnframes())
        except (wave.Error, EOFError) as exc:
            raise TranscriptionError(
                "Fun-ASR expects WAV/PCM audio; the input could not be parsed "
                "as a WAV file."
            ) from exc
        if sampwidth != 2:
            raise TranscriptionError("Fun-ASR expects 16-bit PCM audio.")
        if n_channels > 1:
            import numpy as np

            samples = np.frombuffer(frames, dtype=np.int16)
            samples = samples.reshape(-1, n_channels).mean(axis=1)
            frames = samples.astype(np.int16).tobytes()
        return frames, sample_rate or AUDIO_SAMPLE_RATE

    # -- Event handling ---------------------------------------------------------

    def _recv_event(
        self, ws, deadline: SocketDeadline, budget: _UnusableFrameBudget
    ) -> dict:
        """Receive one JSON object, skipping frames that cannot be one.

        The watchdog can interrupt a receive at shutdown or at the deadline
        even when websocket-client keeps answering PINGs without returning.
        """
        while True:
            ws.settimeout(min(_request_remaining(deadline), self._request_timeout_s))
            try:
                message = ws.recv()
            except Exception:
                _request_remaining(deadline)
                raise
            deadline.remaining()
            budget.received()
            if isinstance(message, (bytes, bytearray)):
                budget.spend()
                continue
            if not message:
                _request_remaining(deadline)
                # `websocket-client` returns "" for every opcode that is
                # neither TEXT nor BINARY, and PING/PONG never reach here
                # because `recv_data_frame` answers them itself -- so this is
                # the server's CLOSE frame. Reading it as "nothing yet, keep
                # waiting" spun this loop until some later socket error, which
                # then reported a connection fault instead of a closed stream
                # (measured: 202 receive calls after the close, still going).
                raise _FunAsrInterrupted(
                    "Fun-ASR closed the connection before the transcription "
                    "was finished."
                )
            try:
                payload = json.loads(message)
            except (ValueError, TypeError):
                budget.spend()
                continue
            if isinstance(payload, dict):
                return payload
            budget.spend()

    @staticmethod
    def _event_name(message: dict) -> str:
        header = message.get("header")
        if isinstance(header, dict):
            return str(header.get("event", ""))
        return ""

    @staticmethod
    def _is_heartbeat(message: dict) -> bool:
        """A `result-generated` whose `sentence.heartbeat` is true.

        The vendor's Paraformer server-events page documents the field as
        "If true, you can skip this result (heartbeat packet)." and nothing
        more; no `sentence_id` is on that page or on the Fun-ASR one. This
        provider asks for heartbeats in `run-task`, so such packets are
        expected during a long pause; read as a sentence, one that carries
        `sentence_end` would close the pending partial early and the real
        final would then be appended a second time. Typed before trusted,
        like `sentence_end`: only a boolean `True` counts.
        """
        payload = message.get("payload")
        if not isinstance(payload, dict):
            return False
        output = payload.get("output")
        if not isinstance(output, dict):
            return False
        sentence = output.get("sentence")
        return isinstance(sentence, dict) and sentence.get("heartbeat") is True

    @staticmethod
    def _sentence_from(message: dict) -> tuple[str, bool]:
        payload = message.get("payload")
        if not isinstance(payload, dict):
            return "", False
        output = payload.get("output")
        if not isinstance(output, dict):
            return "", False
        sentence = output.get("sentence")
        if isinstance(sentence, dict):
            # Typed before trusted: `bool("false")` is True and `str(None)` is
            # "None", and a `sentence_end` that only *looked* true duplicated
            # the pending partial into the final sentence.
            text = sentence.get("text")
            return (
                text if isinstance(text, str) else "",
                sentence.get("sentence_end") is True,
            )
        # Defensive fallback for a flatter schema.
        if isinstance(output.get("text"), str):
            return str(output["text"]), True
        return "", False

    @staticmethod
    def _failure_detail(error_message: object, error_code: object) -> str:
        """What the service said, unwrapped from the shape it said it in.

        `str()` of a nested error object hands the user Python dict syntax
        with the request id in it, capped mid-dict -- the shape
        `read_http_error_detail` already refuses for the HTTP providers, so
        its unwrapping order is shared rather than copied
        (`nested_error_text`). The message's text comes first, then the
        code's, then a JSON dump of whichever of the two is an object with no
        text field, for the same reason the HTTP reader falls back to the
        body text. The code is asked before the dump, and both fields are
        asked rather than `error_message or error_code`: that let a blank
        message -- `"   "`, or `{"message": ""}` -- hide the one diagnostic
        the service sent (measured: "Fun-ASR task failed." for a header
        carrying `Throttling.RateQuota`). It cannot raise, because everything
        reaching here came out of `json.loads` in `_recv_event`.
        """

        def text_of(value: object) -> str:
            if isinstance(value, str):
                return value.strip()
            return nested_error_text(value)

        detail = text_of(error_message) or text_of(error_code)
        if detail:
            return detail
        for value in (error_message, error_code):
            if value is None or isinstance(value, str):
                continue
            if isinstance(value, (dict, list)) and not value:
                continue
            return json.dumps(value, ensure_ascii=False)
        return ""

    def _fail_message(self, message: dict) -> str:
        header = message.get("header")
        if isinstance(header, dict):
            detail = self._failure_detail(
                header.get("error_message"), header.get("error_code")
            )
            if detail:
                return f"Fun-ASR task failed: {detail[:_FAILURE_DETAIL_MAX_CHARS]}"
        return "Fun-ASR task failed."

    # -- Batch transcription ----------------------------------------------------

    @names_a_typed_model
    def transcribe_batch(self, audio_source: AudioInput) -> str:
        # The service's messages and the socket's exceptions are quoted in the
        # errors below; none may show the key a server echoed.
        with errors_scrubbed(self._scrub):
            return self._transcribe_batch(audio_source)

    def _transcribe_batch(self, audio_source: AudioInput) -> str:
        try:
            pcm, sample_rate = self._pcm_from_audio(audio_source)
        except TranscriptionError:
            raise
        except FileNotFoundError as exc:
            raise TranscriptionError(
                "Fun-ASR transcription failed: missing file path."
            ) from exc

        task_id = uuid.uuid4().hex
        self._emit_progress(
            "Uploading audio to Fun-ASR (DashScope) and waiting for transcription..."
        )
        self._raise_if_batch_upload_canceled()
        try:
            ws = self._connect(self._request_timeout_s)
        except Exception as exc:
            raise self._connect_error(exc) from exc

        timeout_message = (
            "Fun-ASR did not finish the transcription within "
            f"{FUNASR_BATCH_MAX_WAIT_S:g} seconds."
        )
        with SocketDeadline(
            FUNASR_BATCH_MAX_WAIT_S,
            timeout_message,
            stop_requested=transcription_shutdown_requested,
        ) as deadline:
            try:
                _request_remaining(deadline)
                if transport := getattr(ws, "sock", None):
                    deadline.track(transport)
                self._raise_if_batch_upload_canceled()
                ws.send(self._run_task_message(task_id, sample_rate))
                started = self._recv_event(ws, deadline, _UnusableFrameBudget())
                self._raise_if_batch_upload_canceled()
                event = self._event_name(started)
                if event == "task-failed":
                    # The refusal of `run-task`, the message carrying the
                    # model; a failure later in the task is not about it.
                    failure = TranscriptionError(self._fail_message(started))
                    mark_model_refusal(failure, self._fail_message(started))
                    raise failure
                if event != "task-started":
                    raise TranscriptionError(
                        f"Fun-ASR: unexpected first event '{event or 'none'}'."
                    )

                # Stream the whole recording, then read results. This is sized for
                # dictation-length clips; a multi-minute file could in theory back
                # up the socket buffers (the streaming path would need a sender
                # thread, as Deepgram does).
                for offset in range(0, len(pcm), _AUDIO_CHUNK_BYTES):
                    _request_remaining(deadline)
                    self._raise_if_canceled()
                    ws.send_binary(pcm[offset : offset + _AUDIO_CHUNK_BYTES])

                _request_remaining(deadline)
                self._raise_if_canceled()
                ws.send(self._finish_task_message(task_id))
                return self._collect_transcript(ws, deadline)
            except (TranscriptionCanceled, TranscriptionError):
                raise
            except (_FunAsrInterrupted, TimeoutError) as exc:
                raise TranscriptionError(str(exc)) from exc
            except Exception as exc:
                if transcription_shutdown_requested():
                    raise TranscriptionError(_SHUTDOWN_MESSAGE) from exc
                if _is_ssl_error(exc):
                    raise TranscriptionError(
                        format_ssl_error_message("Fun-ASR")
                    ) from exc
                raise TranscriptionError(
                    f"Fun-ASR transcription failed: {exc}"
                ) from exc
            finally:
                _close_websocket(ws)

    def _collect_transcript(self, ws, deadline: SocketDeadline) -> str:
        finalized: list[str] = []
        # Kept as a running total rather than summed per frame: summing the
        # list on every sentence is quadratic in the number of sentences,
        # which is exactly what the flood this bound exists for produces.
        finalized_chars = 0
        current = ""
        budget = _UnusableFrameBudget()
        try:
            while True:
                message = self._recv_event(ws, deadline, budget)
                event = self._event_name(message)
                if event == "result-generated":
                    if self._is_heartbeat(message):
                        # The server saying it is alive: an event, so the run
                        # of frames that were not is over, and carried no
                        # further (see `_is_heartbeat`). A heartbeat flood is
                        # therefore bounded only by the request's frame
                        # total and the deadline, which is deliberate --
                        # refusing to count a keepalive would
                        # fail a long recording on the very parameter this
                        # provider asks the service for.
                        budget.reset()
                        continue
                    text, sentence_end = self._sentence_from(message)
                    text = text.strip()
                    if not text and not (sentence_end and current):
                        # A `result-generated` with no payload, a payload that
                        # is not an object, or an empty non-final sentence:
                        # the header names an event and the frame carries
                        # nothing, so it is spent like the junk below. The
                        # reset used to run on the header alone, before the
                        # frame was inspected, so a flood of these spun for
                        # the whole thirty-minute budget with the bound in
                        # place (measured: 1.4 million receive calls in 2 s
                        # against an instant fake) -- and gated on `text or
                        # sentence_end` it still spun for an empty final with
                        # no partial pending, a whitespace-only partial and an
                        # empty flat `output.text` (1.0-1.4 million in 3 s),
                        # none of which changes anything below.
                        budget.spend()
                        continue
                    # An event that carried something: the run of frames that
                    # were not is over. The two terminal events below end the
                    # loop, so nothing reads a reset made for them.
                    budget.reset()
                    if sentence_end:
                        # A final carries the whole sentence and replaces the
                        # partials that led up to it. A final with *no* text
                        # ends the sentence too, and the last partial is then
                        # the best text there is for it: dropping it -- which
                        # `if text: append` on its own did, followed by the
                        # unconditional reset -- returned a truncated
                        # transcript as a clean success. Measured: partial
                        # 'Hallo', empty final, task-finished -> ''.
                        final_text = text or current
                        if final_text:
                            if finalized:
                                # The join's separator: the bound is on the
                                # transcript handed back, and two million
                                # one-character sentences returned twice the
                                # cap with the separators uncounted.
                                finalized_chars += 1
                            finalized.append(final_text)
                            finalized_chars += len(final_text)
                        current = ""
                    else:
                        # Neither empty nor a final -- the gate above admitted
                        # it, so this is a partial with text.
                        current = text
                    # The join at the end separates a pending partial from
                    # the finals before it too; uncounted, a session ending
                    # on a partial handed back one character over the cap.
                    pending = len(current) + (1 if current and finalized else 0)
                    if finalized_chars + pending > _MAX_TRANSCRIPT_CHARS:
                        raise TranscriptionError(
                            "Fun-ASR sent more transcript text than a "
                            "recording can hold "
                            f"({_MAX_TRANSCRIPT_CHARS:,} characters)."
                            + recovered_text_suffix(finalized, current)
                        )
                elif event == "task-finished":
                    break
                elif event == "task-failed":
                    raise TranscriptionError(
                        self._fail_message(message)
                        + recovered_text_suffix(finalized, current)
                    )
                else:
                    # `{}`, or an event name this loop does not act on: an
                    # object, but not an event -- counted like junk, or a
                    # peer alternating one such object with junk spins.
                    budget.spend()
        except TranscriptionError:
            raise
        except (_FunAsrInterrupted, TimeoutError) as exc:
            raise TranscriptionError(
                f"{exc}{recovered_text_suffix(finalized, current)}"
            ) from exc
        except Exception as exc:
            if _is_ssl_error(exc):
                raise TranscriptionError(format_ssl_error_message("Fun-ASR")) from exc
            raise TranscriptionError(
                "Fun-ASR transcription failed: "
                f"{exc}{recovered_text_suffix(finalized, current)}"
            ) from exc
        if current:
            finalized.append(current)
        return normalize_transcript_text(" ".join(p for p in finalized if p))

    # -- Error mapping ----------------------------------------------------------

    def _connect_error(self, exc: Exception) -> TranscriptionError:
        if isinstance(exc, _FunAsrInterrupted):
            return TranscriptionError(str(exc))
        status = getattr(exc, "status_code", None)
        if status in (401, 403):
            return TranscriptionError(
                f"Fun-ASR: Authentication failed (HTTP {status}). "
                "The DashScope API key is invalid, or it is not a "
                "Singapore-region key."
            )
        if status == 429:
            return TranscriptionError(
                "Fun-ASR: Rate limit exceeded (HTTP 429). Wait a moment and try again."
            )
        if _is_ssl_error(exc):
            return TranscriptionError(format_ssl_error_message("Fun-ASR"))
        return TranscriptionError(f"Fun-ASR connection failed: {exc}")

    # -- Connection test --------------------------------------------------------

    def test_connection(self) -> tuple[bool, str]:
        """Validate the key by opening a task and waiting for ``task-started``."""
        timeout = min(self._request_timeout_s, 15)
        timeout_message = (
            f"Fun-ASR connection test timed out after {timeout:g} seconds."
        )
        with SocketDeadline(
            timeout, timeout_message, stop_requested=transcription_shutdown_requested
        ) as deadline:
            try:
                ws = self._connect(deadline.remaining())
            except Exception as exc:
                return False, self._scrub(str(self._connect_error(exc)))
            try:
                _request_remaining(deadline)
                if transport := getattr(ws, "sock", None):
                    deadline.track(transport)
                task_id = uuid.uuid4().hex
                ws.send(self._run_task_message(task_id, AUDIO_SAMPLE_RATE))
                message = self._recv_event(ws, deadline, _UnusableFrameBudget())
                event = self._event_name(message)
                if event == "task-started":
                    return True, "Connection OK — API key is valid."
                if event == "task-failed":
                    return False, self._scrub(self._fail_message(message))
                return False, f"Unexpected response from Fun-ASR ('{event or 'none'}')."
            except Exception as exc:
                if transcription_shutdown_requested():
                    return False, _SHUTDOWN_MESSAGE
                if _is_ssl_error(exc):
                    return False, format_ssl_error_message("Fun-ASR")
                return False, self._scrub(f"Connection failed: {exc}")
            finally:
                _close_websocket(ws)

    # -- Streaming stubs --------------------------------------------------------
    # Fun-ASR's API is realtime, but this app wires it up for batch mode only.

    def start_stream(self, on_partial: StreamingCallback | None = None) -> None:
        raise NotImplementedError(
            "Fun-ASR streaming is not implemented in this app. Use batch mode, "
            "or use an engine that streams."
        )

    def push_audio_chunk(
        self, chunk: bytes, *, block_timeout_s: float | None = None
    ) -> None:
        raise NotImplementedError("Fun-ASR streaming is not implemented.")

    def stop_stream(self) -> str:
        raise NotImplementedError("Fun-ASR streaming is not implemented.")

    def abort_stream(self) -> None:
        raise NotImplementedError("Fun-ASR streaming is not implemented.")
