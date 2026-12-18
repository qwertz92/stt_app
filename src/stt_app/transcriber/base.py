from __future__ import annotations

import contextlib
import functools
import logging
import math
import re
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from concurrent.futures import Future
from contextvars import ContextVar
from pathlib import Path
from typing import NoReturn

from ..config import (
    DEFAULT_LANGUAGE_MODE,
    VALID_LANGUAGE_MODES,
    is_typed_remote_model,
    shown_model_id,
)

_base_logger = logging.getLogger(__name__)

AudioInput = bytes | str | Path
StreamingCallback = Callable[[str], None]
StreamingErrorCallback = Callable[[str], None]
ProgressCallback = Callable[[str], None]


# Set once at application quit. A remote batch wait that keeps polling after
# that keeps the process alive: `ThreadPoolExecutor` registers an exit handler
# that *joins* its workers, and `shutdown(wait=False, cancel_futures=True)`
# does not release a worker that has already started (measured: a poll with a
# 4 s budget kept the interpreter alive for exactly 4 s after shutdown had
# returned). With the shipped thirty-minute budgets the user was left with a
# windowless process holding the single-instance lock, unable to restart the
# app. The poll loops read this between slices of their waits.
_SHUTDOWN = threading.Event()


def request_transcription_shutdown() -> None:
    """Tell every remote wait to give up: the application is exiting."""
    _SHUTDOWN.set()


def transcription_shutdown_requested() -> bool:
    return _SHUTDOWN.is_set()


def reset_transcription_shutdown_for_tests() -> None:
    _SHUTDOWN.clear()


class StreamAudioCancellation:
    """One live recording's audio cancellation and known provider failure."""

    def __init__(self) -> None:
        self._canceled = threading.Event()
        self._lock = threading.Lock()
        self._on_cancel: Callable[[], None] | None = None
        self._provider_failure = False
        self._socket_write_failed = False

    def requested(self) -> bool:
        return self._canceled.is_set() or transcription_shutdown_requested()

    def record_provider_failure(self, *, socket_write: bool = False) -> None:
        """Latch a failure before Cancel, or a write that failed before local close."""
        with self._lock:
            if not self.requested():
                self._provider_failure = True
            if socket_write:
                self._socket_write_failed = True

    def provider_failed_before_cancel(self) -> bool:
        with self._lock:
            return self._provider_failure

    def socket_write_failed(self) -> bool:
        with self._lock:
            return self._socket_write_failed

    def cancel(self) -> None:
        with self._lock:
            self._canceled.set()
            on_cancel, self._on_cancel = self._on_cancel, None
        if on_cancel is not None:
            self._notify(on_cancel)

    def on_cancel(self, callback: Callable[[], None]) -> None:
        with self._lock:
            if not self.requested():
                self._on_cancel = callback
                return
        self._notify(callback)

    def clear_callback(self) -> None:
        with self._lock:
            self._on_cancel = None

    @staticmethod
    def _notify(callback: Callable[[], None]) -> None:
        try:
            callback()
        except Exception:
            # The stop stays latched and normal teardown can retry.
            _base_logger.exception(
                "Could not notify the streaming sender of cancellation."
            )


class RemoteStreamAudio:
    """Attach a cancellation to one remote stream as it opens."""

    _next_stream_audio_cancellation: StreamAudioCancellation | None = None

    def set_stream_audio_cancellation(
        self, cancellation: StreamAudioCancellation
    ) -> None:
        """Pass the controller's cancellation to the next stream's senders."""
        self._next_stream_audio_cancellation = cancellation

    def _take_stream_audio_cancellation(self) -> StreamAudioCancellation:
        cancellation = self._next_stream_audio_cancellation
        self._next_stream_audio_cancellation = None
        return cancellation if cancellation is not None else StreamAudioCancellation()


class TranscriptionError(RuntimeError):
    pass


class IncompleteStreamError(TranscriptionError):
    """A failed streaming stop with text the caller can still recover."""

    def __init__(self, message: str, partial_text: str) -> None:
        super().__init__(message)
        self.partial_text = partial_text


class ModelNotCachedError(TranscriptionError):
    """A local model is not on this PC and "Never download models" forbids fetching.

    The controller shows the readable "not on this PC" text for it and logs
    this message, whose raw model id and docs path mean little to a user.
    """


class TranscriptionCanceled(Exception):
    """Raised inside a transcriber when a cooperative cancel was requested.

    Transcribers that support stopping mid-run (e.g. faster-whisper between
    segments) accept a cancel-check callable via ``set_cancel_check`` and raise
    this when it returns True. It is intentionally not a ``TranscriptionError``
    so callers can distinguish a user cancel from a real failure.
    """


class StreamDrainCanceled(TranscriptionCanceled):
    """Stop reached the drain boundary without an acknowledgment after Cancel."""

    def __init__(self) -> None:
        super().__init__("Streaming stopped before queued audio could be sent.")

    def raise_with_partial(self, text: str) -> NoReturn:
        if text.strip():
            raise IncompleteStreamError(str(self), text) from self
        raise self


# The statuses vendors answer an unknown or unsupported model with: 400 and
# 422 for an invalid request field, 404 for OpenAI's `model_not_found`.
# 401/403 (key, access), 408/429 (time, rate) and 413 (size) are never about
# the model.
MODEL_REFUSAL_STATUSES = frozenset({400, 404, 422})
# The attribute `model_refusal_marked` sets on a failure of the request that
# carries the model id; `names_a_typed_model` reads it.
_REFUSED_MODEL_ATTR = "stt_refused_model"
_MENTIONS_MODEL = re.compile(r"model", re.IGNORECASE)


def typed_model_note(engine: str, model: str, provider_name: str) -> str:
    """The sentence a refusal of a model id outside the roster carries; ""
    for a roster id. It may have been typed or picked from a Refresh list,
    so it says neither."""
    if not is_typed_remote_model(engine, model):
        return ""
    return (
        f"The model id '{shown_model_id(model)}' is not one this app version was "
        f"tested with; if {provider_name} does not offer it, pick a listed "
        "model in Settings."
    )


def _http_status(error: BaseException) -> int | None:
    """The HTTP status an exception carries: urllib's `code`, an SDK's
    `status_code`; None for anything else."""
    for name in ("code", "status_code"):
        value = getattr(error, name, None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _chain(error: BaseException):
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__ or current.__context__


def vendor_detail_of(error: BaseException) -> str:
    """What the vendor said in an HTTP error: the detail
    `_http_utils.read_http_error_detail` read from its body (kept on the
    exception, redacted), or an SDK exception's own message."""
    cached = getattr(error, "stt_vendor_detail", None)
    if isinstance(cached, str):
        return cached
    if isinstance(error, OSError) and _http_status(error) is not None:
        # urllib's HTTPError before its body was read says only the phrase.
        return ""
    return str(error)


def mark_model_refusal(error: BaseException, vendor_text: str) -> None:
    """Mark `error` as the vendor refusing the model when its own words name
    a model. For a refusal that carries no HTTP status (a WebSocket task
    failing as its first event)."""
    if _MENTIONS_MODEL.search(vendor_text or ""):
        setattr(error, _REFUSED_MODEL_ATTR, True)


def _refuses_the_model(error: BaseException) -> bool:
    for current in _chain(error):
        status = _http_status(current)
        if status is not None:
            return status in MODEL_REFUSAL_STATUSES and bool(
                _MENTIONS_MODEL.search(vendor_detail_of(current))
            )
    return False


@contextlib.contextmanager
def model_refusal_marked():
    """Wrap the one request that carries the model id (never an upload, a
    poll, a result fetch or a delete). A failure leaving it is marked as the
    vendor refusing the model only when it is an HTTP refusal with a status
    of `MODEL_REFUSAL_STATUSES` and the vendor's own detail is about a model
    -- "Audio file is too short" on the same request is not. The id itself
    is never searched for. A timeout or a connection error carries no status
    and is never marked.
    """
    try:
        yield
    except Exception as exc:
        if _refuses_the_model(exc):
            setattr(exc, _REFUSED_MODEL_ATTR, True)
        raise


def marks_model_refusal(method):
    """`model_refusal_marked` around a method that sends exactly the request
    carrying the model id."""

    @functools.wraps(method)
    def wrapper(*args, **kwargs):
        with model_refusal_marked():
            return method(*args, **kwargs)

    return wrapper


def is_marked_model_refusal(error: BaseException) -> bool:
    """Whether `error`, or one it was raised from, is marked as the vendor
    refusing the model."""
    return any(getattr(item, _REFUSED_MODEL_ATTR, False) for item in _chain(error))


def keep_model_refusal_mark(source: BaseException, target: BaseException) -> None:
    """Carry the mark onto an exception raised in place of `source` without
    chaining it (a redacted copy)."""
    if is_marked_model_refusal(source):
        setattr(target, _REFUSED_MODEL_ATTR, True)


# Starts the text a failure reports as already received
# (`_http_utils.recovered_text_suffix`); the model note goes before it, right
# after the vendor's own words.
RECEIVED_BEFORE_FAILURE = " Received before the failure: "


def _with_note(message: str, note: str) -> str:
    message, marker, received = message.partition(RECEIVED_BEFORE_FAILURE)
    message = message.rstrip()
    if message and message[-1] not in ".!?":
        message += "."
    return f"{message} {note}{marker}{received}"


def names_a_typed_model(method):
    """Decorate a provider's `transcribe_batch`: a failure marked by
    `model_refusal_marked` gets `self._typed_model_note` (from
    `typed_model_note`) appended; anything else passes unchanged.

    Only a plain `TranscriptionError` is reworded: a subclass carries state
    (recovered text) that its own handler reads.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except TranscriptionError as exc:
            note = self._typed_model_note
            if (
                not note
                or type(exc) is not TranscriptionError
                or not is_marked_model_refusal(exc)
            ):
                raise
            raise TranscriptionError(_with_note(str(exc), note)) from exc

    return wrapper


@contextlib.contextmanager
def canceled_download_is_a_cancel():
    """Report a canceled model download as a canceled transcription.

    A transcriber that finds its model missing downloads it from its own load
    path, and that download waits for the single machine-wide slot. Pressing
    Cancel there raises ``ModelDownloadCanceled``, which every local engine
    then presented as "Failed to download ...", i.e. an error dialog for
    something the user had just asked for. It is also what a shutdown raises,
    which is not a failure either.
    """
    from ..model_download_coordinator import ModelDownloadCanceled

    try:
        yield
    except ModelDownloadCanceled as exc:
        raise TranscriptionCanceled(str(exc)) from exc


# Locale markers some models emit inline in their output. Nemotron does this
# in automatic-language mode: the transcript comes back with "<de-DE>" or
# "<|en|>" spliced into the words, and those tokens are then pasted straight
# into the user's document. They are model metadata that leaked through the
# decoder, never something that was said.
#
# The language subtag is matched against the codes this app actually
# supports, not against "any two or three letters". Shape alone is not
# enough: "<to-DO>", "<err-404>", "<job-ID>", "<btn-OK>" and "<|pad|>" all
# have a perfectly valid locale shape and are ordinary dictation, and they
# were being deleted without trace. A model can only announce a language the
# app knows about, so the real list is both the tightest and the correct
# filter -- of every false positive found, only "tr" (Turkish) is a real
# code, and a bare "<tr>" is excluded anyway.
_KNOWN_LANGUAGE_CODES = sorted(
    (code for code in VALID_LANGUAGE_MODES if code and code != "auto"),
    key=len,
    reverse=True,
)
# `(?i:...)` keeps the case-insensitivity on the language subtag only, so
# "<DE-DE>" is caught while "<as-is>" is not.
_LANGUAGE_ALTERNATION = "(?i:{})".format(
    "|".join(re.escape(code) for code in _KNOWN_LANGUAGE_CODES)
)
# Optional BCP-47 script ("Hans"), then a MANDATORY region: two UPPERCASE
# letters or three digits. The region case is load-bearing, and matching it
# case-insensitively was a real regression -- 23 of the supported language
# codes are ordinary English or German words ("as", "is", "it", "no", "so",
# "or", "be", "my", "am", "he", "hi", "id", "la", "da", "ne", "ka", "ha",
# "si", "ta", "te", "pa", "ba", "sa"), so "<as-is>", "<no-go>", "<is-ok>",
# "<my-id>" and "<so-so>" were being deleted out of real dictation. A model
# announcing a locale writes the region in upper case; a person dictating a
# hyphenated word does not.
#
# The region is mandatory because "<de>" on its own is indistinguishable
# from markup. A script-only tag ("<zh-Hans>") is therefore not matched --
# accepted, since no model in use emits that form.
_SUBTAGS = r"(?:-[A-Za-z]{4})?(?:-(?:[A-Z]{2}|[0-9]{3}))"
_LANGUAGE_TAG_PATTERN = re.compile(
    "|".join(
        (
            # <|en|>, <|de-DE|> -- the pipe wrapper is unambiguous on its own
            rf"<\|(?:{_LANGUAGE_ALTERNATION})(?:-[A-Za-z0-9]{{2,8}})*\|>",
            # <de-DE>, <zh-Hans-CN>, <es-419>
            rf"<(?:{_LANGUAGE_ALTERNATION}){_SUBTAGS}>",
        )
    ),
)


def strip_language_tags(text: str) -> str:
    """Remove inline locale markers a model leaked into its transcript.

    Whitespace-preserving on purpose. This runs per decoded chunk in the
    streaming path and the caller concatenates the results, so trimming the
    ends would weld the last word of one chunk onto the first word of the
    next ("Guten Tag" + " heute" becoming "Guten Tagheute").
    """
    if not text or "<" not in text:
        return text
    cleaned = _LANGUAGE_TAG_PATTERN.sub("", text)
    if cleaned == text:
        return text
    return re.sub(r"[ 	]{2,}", " ", cleaned)


_STREAM_CANCEL_SCOPE: ContextVar[tuple[object, StreamCancellation] | None] = ContextVar(
    "stream_cancel_scope", default=None
)


class StreamCancellation:
    """Cancellation of one local stream, including before finalization starts."""

    def __init__(self) -> None:
        self.check: Callable[[], bool] | None = None
        self.abort_requested = threading.Event()
        self.observed = False

    def requested(self) -> bool:
        if self.abort_requested.is_set():
            self.observed = True
        check = self.check
        if not self.observed and check is not None and check():
            self.observed = True
        return self.observed

    @contextlib.contextmanager
    def bind(self, transcriber: ITranscriber):
        # Shared loading and decoding code polls the stream's check on its
        # worker thread. A cache reuse or late worker still sees its own check.
        token = _STREAM_CANCEL_SCOPE.set((transcriber, self))
        try:
            yield
        finally:
            _STREAM_CANCEL_SCOPE.reset(token)


class ITranscriber(ABC):
    #: Polled while the transcriber waits for something interruptible. Every
    #: engine now needs one, not just the ones that can stop mid-decode: since
    #: the download slot became machine-wide, a model fetch can wait on another
    #: *process* -- a benchmark worker pulling several GB, say -- and without a
    #: cancel check that wait is unbreakable. It runs on the single
    #: transcription worker, so it would block every later dictation too, with
    #: the overlay stuck in Processing and Cancel unable to do anything.
    _cancel_check: Callable[[], bool] | None = None

    @abstractmethod
    def transcribe_batch(self, audio_source: AudioInput) -> str:
        raise NotImplementedError

    #: Latched once a cancel check has raised, so the traceback is logged
    #: exactly once per installed check instead of on every poll.
    _cancel_check_failed = False

    def set_cancel_check(self, cancel_check: Callable[[], bool] | None) -> None:
        """Install the callable polled during cancellable waits.

        Subclasses that can additionally stop *mid-decode* (faster-whisper,
        between segments) override this only to document that; the stored
        attribute is the same one.
        """
        self._cancel_check = cancel_check
        self._cancel_check_failed = False

    def _is_cancel_requested(self) -> bool:
        """Whether the installed check asks to stop, never raising.

        A check that raises must not fail the transcription: it is a
        controller-side callable, and losing a finished dictation because a
        cancel poll misbehaved is strictly worse than not being cancellable.
        The traceback is logged once per installed check -- the ONNX/WebGPU
        reader polls this every 0.25 s, so a broken check otherwise wrote the
        same traceback to the log several times a second for the whole run.
        """
        stream_scope = _STREAM_CANCEL_SCOPE.get()
        check = (
            stream_scope[1].requested
            if stream_scope is not None and stream_scope[0] is self
            else self._cancel_check
        )
        if check is None:
            return False
        try:
            return bool(check())
        except Exception:
            if not self._cancel_check_failed:
                self._cancel_check_failed = True
                _base_logger.exception(
                    "%s cancel check raised; ignoring it for this run.",
                    type(self).__name__,
                )
            return False

    def _raise_if_canceled(self) -> None:
        """Stop the current transcription if a cancel was requested."""
        if self._is_cancel_requested():
            raise TranscriptionCanceled()

    def _raise_if_batch_upload_canceled(self) -> None:
        """Check for Quit or Cancel before sending a new batch audio body."""
        if transcription_shutdown_requested():
            raise TranscriptionCanceled("The application is shutting down.")
        self._raise_if_canceled()

    def set_language_mode(self, mode: str) -> None:
        """Apply a language selection to an already-created transcriber.

        Every provider reads the language when a request or stream starts, so
        a language change must never force a new runtime object (for local
        models that would mean reloading the whole model). Subclasses that
        restrict the accepted values override ``_normalize_language_mode``.
        """
        self._language_mode = self._normalize_language_mode(mode)

    def _normalize_language_mode(self, mode: str) -> str:
        return str(mode or DEFAULT_LANGUAGE_MODE).strip().lower()

    def start_stream(
        self,
        on_partial: StreamingCallback | None = None,
        on_error: StreamingErrorCallback | None = None,
    ) -> None:
        raise NotImplementedError("Streaming is not supported by this engine.")

    def push_audio_chunk(
        self, chunk: bytes, *, block_timeout_s: float | None = None
    ) -> None:
        """Hand one PCM16 chunk to the live stream.

        `block_timeout_s` is `None` for the PortAudio callback, which must not
        block: a provider with a bounded queue then fails the stream instead of
        waiting. A number is the caller saying "I am on a thread that may
        wait": the controller's preconnect flush passes one, because it hands
        over seconds of buffered audio at once and a provider queue holding
        only a few seconds otherwise rejects the overflow. A provider that
        does not queue with a bound ignores the argument.
        """
        raise NotImplementedError("Streaming is not supported by this engine.")

    def stop_stream(self) -> str:
        """Finalize the stream. An IncompleteStreamError also carries the received text."""
        raise NotImplementedError("Streaming is not supported by this engine.")

    def abort_stream(self) -> Future[None] | None:
        """Abort the stream, returning a completion future if its worker can outlive the call."""
        raise NotImplementedError("Streaming is not supported by this engine.")


Transcriber = ITranscriber


class ProgressReporter:
    _logger = logging.getLogger(__name__)

    def __init__(self) -> None:
        self._progress_callback: ProgressCallback | None = None

    def set_progress_callback(self, callback: ProgressCallback | None) -> None:
        self._progress_callback = callback

    def _emit_progress(self, text: str) -> None:
        if self._progress_callback is None:
            return
        try:
            self._progress_callback(text)
        except Exception:
            self._logger.debug("Progress callback raised", exc_info=True)


def _clock(total: int) -> str:
    """`m:ss`, or `h:mm:ss` past an hour."""
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


_GAP_MARKER_PATTERN = re.compile(
    r"\[no text returned for \d+:\d{2}(?::\d{2})?-\d+:\d{2}(?::\d{2})?\]"
)


def gap_marker(start_s: float, end_s: float) -> str:
    """The marker an empty part that held sound leaves in the transcript.

    The start rounds down and the end up, so even a tail a fraction of a
    second long reads as a stretch rather than `3:00-3:00`.
    """
    return (
        f"[no text returned for {_clock(math.floor(start_s))}-"
        f"{_clock(math.ceil(end_s))}]"
    )


def transcript_has_gap(text: str) -> bool:
    """Whether a transcript carries a gap marker. The controller asks, because
    a transcript with a gap must keep its recording: the marker tells the user
    to listen to that stretch, and with `save_last_wav` off a completed
    recording is deleted."""
    return bool(_GAP_MARKER_PATTERN.search(text or ""))
