"""Local NeMo ASR models served by the pure-Python `onnx-asr` runtime.

This is a third local ONNX path, separate from the Cohere/Granite Node runtime
(`local_webgpu_asr`) and from Nemotron's ONNX Runtime GenAI path
(`local_nemotron`). It needs no Node.js and no additional ONNX Runtime: onnx-asr
resolves the same `onnxruntime` distribution the app already carries.

Every model here is batch-only. Their download, cache detection, size
estimation and deletion go through the shared layouts in `local_webgpu_asr`, so
only inference lives here.
"""

from __future__ import annotations

import io
import logging
import threading
import wave
from collections.abc import Callable
from pathlib import Path

import numpy as np

from ..config import (
    AUDIO_SAMPLE_RATE,
    DEFAULT_LANGUAGE_MODE,
    DOC_MODELS_PATH,
    FLUID_SPEECH_PRO_MODEL_SIZE,
    LOCAL_ONNX_ASR_MODEL_SIZES,
    LOCAL_ONNX_MODEL_PRECISION,
    NEVER_DOWNLOAD_LABEL,
    PARAKEET_MODEL_SIZE,
    language_modes_for_selection,
)
from ._audio_decode import decode_normalized_audio
from .base import (
    AudioInput,
    ITranscriber,
    ModelNotCachedError,
    ProgressReporter,
    TranscriptionCanceled,
    TranscriptionError,
    canceled_download_is_a_cancel,
)

logger = logging.getLogger(__name__)

# onnx-asr's registry name for each app model. The name selects the model type
# (preprocessor, decoding loop), not the weights, which come from the folder:
# Fluid Speech Pro is Parakeet TDT 0.6B v3 post-trained, but its repository's
# own `config.json` names the generic `nemo-conformer-tdt` type (onnx-asr's
# documented way to load it), so that is what it is loaded as.
_ONNX_ASR_MODEL_NAMES: dict[str, str] = {
    PARAKEET_MODEL_SIZE: "nemo-parakeet-tdt-0.6b-v3",
    FLUID_SPEECH_PRO_MODEL_SIZE: "nemo-conformer-tdt",
}

# How often the watchdog asks whether the user cancelled. ONNX Runtime reacts
# to the terminate flag within a few milliseconds, so this interval is the
# whole perceived cancel latency.
_CANCEL_POLL_INTERVAL_S = 0.1
# Depth of the search for the model's ONNX sessions. Verified against onnx-asr
# 0.12: two levels for the encoder/decoder (``model.asr._encoder``), three for
# the resamplers (``model.resampler._preprocessors[rate]``) and **four** for
# the mel preprocessor, which onnx-asr wraps twice
# (``model.asr._preprocessor.preprocessor._preprocessor``, i.e.
# ``ConcurrentPreprocessor`` -> ``OnnxPreprocessor`` -> ``InferenceSession``).
# 5 leaves one level of headroom.
_SESSION_SEARCH_MAX_DEPTH = 5


class _RunAbortHandle:
    """The abort switch shared by every ONNX Runtime call of one recognize().

    ONNX Runtime aborts a run that is already executing when ``terminate`` is
    set on the ``RunOptions`` it was started with, from any thread. That is the
    only way to interrupt this runtime: onnx-asr exposes no callback, and its
    encoder pass is a single call that runs for seconds on a long recording.
    """

    def __init__(self) -> None:
        import onnxruntime as rt

        self.options = rt.RunOptions()
        self.aborted = False

    def abort(self) -> None:
        self.aborted = True
        # Latches: ONNX Runtime never clears it, which is why each transcription
        # builds a fresh handle instead of reusing one.
        self.options.terminate = True


class _CancelWatchdog:
    """Polls the cancel check and trips the abort handle when it fires."""

    def __init__(
        self,
        handle: _RunAbortHandle,
        cancel_check: Callable[[], bool] | None,
    ) -> None:
        self._handle = handle
        self._cancel_check = cancel_check
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._cancel_check is None:
            return
        self._thread = threading.Thread(
            target=self._poll,
            name="stt_app_onnx_asr_cancel",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=_CANCEL_POLL_INTERVAL_S * 5)

    def _poll(self) -> None:
        check = self._cancel_check
        if check is None:
            return
        while not self._stop.wait(_CANCEL_POLL_INTERVAL_S):
            try:
                canceled = bool(check())
            except Exception:
                logger.exception("onnx-asr cancel check raised; ignoring")
                return
            if canceled:
                self._handle.abort()
                return


def resolve_or_download_onnx_model(
    model_size: str,
    model_dir: str,
    *,
    offline_mode: bool,
    cancel_check: Callable[[], bool] | None,
) -> Path:
    """Path of a complete local snapshot, downloading it first if it is absent.

    Shared by every transcriber that loads one of the layouts in
    `local_webgpu_asr` from its own load path. Each import stays inside the
    function, and from the same module as before, so the existing monkeypatch
    targets keep working.
    """
    from .local_webgpu_asr import resolve_cached_webgpu_model_path

    cached = resolve_cached_webgpu_model_path(model_size, model_dir)
    if cached is not None:
        return cached
    if offline_mode:
        raise ModelNotCachedError(
            f"Local model '{model_size}' is not cached locally. "
            f'Turn off "{NEVER_DOWNLOAD_LABEL}" or download it first. '
            f"See {DOC_MODELS_PATH}."
        )
    from ..local_model_download import download_model_via_worker_process
    from ..model_download_coordinator import run_coordinated_download

    def _canceled() -> bool:
        return cancel_check is not None and cancel_check()

    # Through the single slot, like every other download in the process.
    with canceled_download_is_a_cancel():
        run_coordinated_download(
            model_size,
            model_dir,
            lambda: download_model_via_worker_process(
                model_size, model_dir, cancel_check=_canceled
            ),
            cancel_check=cancel_check,
        )
    cached = resolve_cached_webgpu_model_path(model_size, model_dir)
    if cached is None:
        raise TranscriptionError(
            f"Downloaded '{model_size}' but no complete "
            f"{LOCAL_ONNX_MODEL_PRECISION.get(model_size, 'ONNX')} snapshot "
            f"was found. See {DOC_MODELS_PATH}."
        )
    return cached


def _pcm_bytes_to_float32(data: bytes) -> np.ndarray:
    """Convert 16-bit little-endian PCM to the float32 waveform onnx-asr wants."""
    if len(data) % 2:
        data = data[:-1]
    samples = np.frombuffer(data, dtype="<i2").astype(np.float32)
    return samples / 32768.0


# Frames decoded per block by `_read_wav_float32`: 256 Ki frames is 0.5-3 MB of
# PCM for one to six channels, and a block's float32 copy and channel mean add
# at most three times that. A header may declare thousands of channels, which
# would make the same frame count that many times larger, so a block is also
# capped at the bytes six channels take.
_WAV_BLOCK_FRAMES = 1 << 18
_WAV_BLOCK_MAX_BYTES = _WAV_BLOCK_FRAMES * 2 * 6


def _source_size(source: str | Path | io.BytesIO) -> int:
    if isinstance(source, io.BytesIO):
        with source.getbuffer() as view:
            return view.nbytes
    return Path(source).stat().st_size


class _UnsupportedPcmWav(TranscriptionError):
    """The fast PCM reader cannot identify the input's audio encoding, or the
    caller asked for another sample rate than the file's."""


def _read_wav_float32(
    source: str | Path | io.BytesIO,
    *,
    extra_pcm_widths: bool = False,
    required_rate: int | None = None,
    check_canceled: Callable[[], None] | None = None,
) -> tuple[np.ndarray, int]:
    """Decode a PCM WAV from a path or an in-memory buffer to mono float32.

    With `required_rate`, a file at another rate is refused (as
    `_UnsupportedPcmWav`) from its header, before any audio is read: this
    reader does not resample, and the caller sends such a file to the decoder
    that does.

    Both the path and the bytes branch go through here so they cannot drift on
    validation; an earlier copy of this logic omitted the sample-width check and
    silently reinterpreted 24-bit audio as 16-bit.

    The data is decoded one block at a time straight into the result, so the
    peak is the mono float32 waveform plus one block. Reading the whole data
    chunk and converting it twice held about five times the file's size (1,325
    MB for a 265 MB file), and a two-hour 48 kHz stereo import is 1.4 GB.
    The result is the same bytes either way: a block is a whole number of
    frames, and a channel mean is taken per frame.
    """
    handle_source = source if isinstance(source, io.BytesIO) else str(source)
    try:
        with wave.open(handle_source, "rb") as handle:
            sample_width = handle.getsampwidth()
            channels = handle.getnchannels()
            sample_rate = handle.getframerate()
            if sample_rate <= 0:
                raise TranscriptionError(
                    "Could not read WAV audio: the file declares a sample rate of "
                    f"{sample_rate} Hz."
                )
            if required_rate is not None and sample_rate != required_rate:
                raise _UnsupportedPcmWav(
                    f"This reader does not resample {sample_rate} Hz audio."
                )
            if sample_width != 2 and not (extra_pcm_widths and sample_width in (1, 4)):
                raise _UnsupportedPcmWav(
                    "Only 16-bit PCM WAV audio is supported by this reader."
                )
            waveform = _decode_pcm_wav_blocks(
                handle, channels, sample_width, _source_size(source), check_canceled
            )
    except (TranscriptionError, TranscriptionCanceled):
        raise
    except (wave.Error, EOFError) as exc:
        raise _UnsupportedPcmWav(f"Could not read WAV audio: {exc}") from exc
    except (OSError, OverflowError, MemoryError) as exc:
        raise TranscriptionError(f"Could not read WAV audio: {exc}") from exc
    return waveform, sample_rate


def _decode_pcm_wav_blocks(
    handle: wave.Wave_read,
    channels: int,
    sample_width: int,
    source_bytes: int,
    check_canceled: Callable[[], None] | None,
) -> np.ndarray:
    """Mono float32 waveform of an open PCM WAV, decoded block by block.

    The buffer is sized by the frames the file can hold, not by the header's
    count alone: a damaged header may declare billions. A trailing partial
    frame (a cut file) is dropped, as it always was.
    """
    dtype = {1: "u1", 2: "<i2", 4: "<i4"}[sample_width]
    scale = 1 << (sample_width * 8 - 1)
    frame_bytes = sample_width * channels
    capacity = min(handle.getnframes(), source_bytes // frame_bytes)
    waveform = np.empty(capacity, dtype=np.float32)
    block_frames = max(1, min(_WAV_BLOCK_FRAMES, _WAV_BLOCK_MAX_BYTES // frame_bytes))
    filled = 0
    while filled < capacity:
        if check_canceled is not None:
            check_canceled()
        raw = handle.readframes(min(block_frames, capacity - filled))
        frames = len(raw) // frame_bytes
        if frames == 0:
            break
        block = np.frombuffer(raw, dtype=dtype, count=frames * channels)
        block = block.astype(np.float32)
        if sample_width == 1:
            block -= scale
        block /= scale
        if channels > 1:
            block = block.reshape(-1, channels).mean(axis=1)
        waveform[filled : filled + frames] = block
        filled += frames
    # A view avoids copying the result if a truncated file fills fewer frames
    # than its header promised.
    return waveform[:filled]


def read_local_audio(
    audio_source: AudioInput,
    *,
    target_rate: int = AUDIO_SAMPLE_RATE,
    allow_raw_pcm: bool = True,
    normalize_rate: bool = False,
    check_canceled: Callable[[], None] | None = None,
) -> tuple[np.ndarray, int]:
    """Read app recordings and normalize other supported file encodings.

    Returns mono float32 samples and their rate. Every container but PCM WAV
    comes back at `target_rate`; a PCM WAV keeps the file's own rate, which the
    onnx-asr runtime resamples itself. With `normalize_rate` a PCM WAV at
    another rate than `target_rate` goes through the decoder too, so the rate
    returned is always `target_rate` and one resampler (PyAV's, with its
    anti-aliasing filter) serves every import format. A WAV already at
    `target_rate`, which is every recording the app makes, keeps the fast
    reader.
    """
    if isinstance(audio_source, (str, Path)):
        source = Path(audio_source)
    elif isinstance(audio_source, (bytes, bytearray)):
        payload = bytes(audio_source)
        if allow_raw_pcm and payload[:4] != b"RIFF":
            return _pcm_bytes_to_float32(payload), AUDIO_SAMPLE_RATE
        source = io.BytesIO(payload)
    else:
        raise TranscriptionError("Unsupported audio input for a local model.")

    try:
        return _read_wav_float32(
            source,
            extra_pcm_widths=True,
            required_rate=target_rate if normalize_rate else None,
            check_canceled=check_canceled,
        )
    except _UnsupportedPcmWav:
        if isinstance(source, io.BytesIO):
            source.seek(0)
        waveform = decode_normalized_audio(
            source, target_rate=target_rate, check_canceled=check_canceled
        )
        return waveform, target_rate


class LocalOnnxAsrTranscriber(ITranscriber, ProgressReporter):
    """Batch transcription for Parakeet TDT (v3, Fluid Speech Pro) via `onnx-asr`."""

    def __init__(
        self,
        model_size: str,
        language_mode: str = DEFAULT_LANGUAGE_MODE,
        *,
        offline_mode: bool = False,
        model_dir: str = "",
    ) -> None:
        ProgressReporter.__init__(self)
        if model_size not in LOCAL_ONNX_ASR_MODEL_SIZES:
            raise TranscriptionError(f"Unsupported onnx-asr model '{model_size}'.")
        self.model_size = model_size
        self.offline_mode = bool(offline_mode)
        self.model_dir = model_dir or ""
        self._language_mode = self._normalize_language_mode(language_mode)
        self._model: object | None = None
        self._model_lock = threading.Lock()
        # One recognize() at a time: the abort handle below is per call and the
        # wrapped sessions are shared, so overlapping runs would let a cancel
        # for one abort the other.
        self._inference_lock = threading.Lock()
        self._abort_handle: _RunAbortHandle | None = None
        # The sessions whose run() we replaced, so close() can put the
        # originals back -- see `_unwrap_cancel_hooks`.
        self._wrapped_sessions: list[object] = []
        # Reported to the benchmark and the runtime status line. This runtime is
        # CPU-only by construction: onnx-asr offers no DirectML path that can
        # coexist with the ONNX Runtime the app already ships (installing
        # `onnxruntime-directml` overwrites it and breaks onnxruntime-genai).
        self.runtime_device = "cpu"
        self.gpu_available = False
        self.runtime_details_text = ""
        self.runtime_warning = (
            "This model runs on CPU. onnx-asr has no GPU path here that can "
            "coexist with the app's ONNX Runtime."
        )

    def runtime_status_text(self) -> str:
        return "onnx-asr runtime active on CPU"

    # -- language ---------------------------------------------------------

    def _normalize_language_mode(self, mode: str) -> str:
        """Restrict to the modes this model offers (``auto`` alone).

        The language is never sent to the runtime: Parakeet TDT v3 is
        implicitly multilingual and ignores the argument, so passing it would
        only invite the illusion of control, and Fluid Speech Pro, the same
        model post-trained, is treated the same.
        """
        requested = str(mode or DEFAULT_LANGUAGE_MODE).strip().lower()
        supported = language_modes_for_selection("local", self.model_size)
        if requested in supported:
            return requested
        fallback = supported[0]
        logger.warning(
            "Language '%s' is not supported by '%s'; using '%s' instead.",
            requested,
            self.model_size,
            fallback,
        )
        return fallback

    # -- model lifecycle --------------------------------------------------

    def _resolve_model_path(self) -> Path:
        return resolve_or_download_onnx_model(
            self.model_size,
            self.model_dir,
            offline_mode=self.offline_mode,
            # `_is_cancel_requested`, not the raw attribute: a check that
            # raises must never fail the work, and the coordinator re-raises
            # whatever escapes it.
            cancel_check=self._is_cancel_requested,
        )

    def _load_model(self) -> object:
        try:
            import onnx_asr
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise TranscriptionError(
                "The onnx-asr runtime is not installed. Reinstall the "
                "application dependencies and try again."
            ) from exc

        model_path = self._resolve_model_path()
        self._emit_progress(
            f"Loading {self.model_size}: {self.runtime_status_text()}..."
        )
        try:
            model = onnx_asr.load_model(
                _ONNX_ASR_MODEL_NAMES[self.model_size],
                str(model_path),
                quantization="int8",
            )
        except Exception as exc:
            raise TranscriptionError(
                f"Failed to load local model '{self.model_size}': {exc}"
            ) from exc
        self._install_cancel_hooks(model)
        return model

    def _install_cancel_hooks(self, model: object) -> int:
        """Route every ONNX Runtime call of this model through our RunOptions.

        onnx-asr has no cancel hook of its own: ``recognize()`` is one blocking
        call, and for a minute of audio its encoder pass alone runs for seconds
        while pressing Cancel does nothing -- the transcription keeps a CPU core
        busy and blocks the single transcription worker behind it. Wrapping the
        sessions is what makes ``RunOptions.terminate`` reachable.

        Returns the number of wrapped sessions. Zero means the runtime's layout
        changed; the transcription still runs, only its mid-run cancel is gone.
        """
        import onnxruntime as rt

        sessions: list[object] = []
        seen: set[int] = set()
        # An explicit work list rather than a recursive local function: a
        # closure that calls itself is a reference cycle through its own cell,
        # and the cell also holds `sessions`. That kept every session alive
        # until the cyclic collector ran -- defeating the unwrapping below.
        pending: list[tuple[object, int]] = [(model, 0)]
        while pending:
            obj, depth = pending.pop()
            if depth > _SESSION_SEARCH_MAX_DEPTH or id(obj) in seen:
                continue
            seen.add(id(obj))
            if isinstance(obj, rt.InferenceSession):
                sessions.append(obj)
                continue
            if isinstance(obj, dict):
                children: object = obj.values()
            elif isinstance(obj, (list, tuple, set)):
                children = obj
            elif hasattr(obj, "__dict__"):
                children = vars(obj).values()
            else:
                continue
            # Snapshot: ``vars(obj).values()`` is a live view.
            pending.extend(
                (child, depth + 1)
                for child in list(children)  # type: ignore[call-overload]
            )

        self._unwrap_cancel_hooks()
        for session in sessions:
            self._wrap_session_run(session)
        self._wrapped_sessions = sessions
        if not sessions:
            logger.warning(
                "No ONNX sessions found on the loaded '%s' model; a running "
                "transcription cannot be canceled.",
                self.model_size,
            )
        return len(sessions)

    def _wrap_session_run(self, session: object) -> None:
        original = session.run  # type: ignore[attr-defined]

        def run_with_abort(
            output_names: object,
            input_feed: object,
            run_options: object = None,
            _original: Callable[..., object] = original,
        ) -> object:
            handle = self._abort_handle
            if handle is None:
                return _original(output_names, input_feed, run_options)
            if handle.aborted:
                # Between two calls of a decode loop: stop without waiting for
                # ONNX Runtime to notice the flag.
                raise TranscriptionCanceled()
            if run_options is not None:
                logger.debug(
                    "Replacing caller-supplied RunOptions so the run stays "
                    "cancelable; onnx-asr 0.12 passes none."
                )
            return _original(output_names, input_feed, handle.options)

        session.run = run_with_abort  # type: ignore[attr-defined]

    def _unwrap_cancel_hooks(self) -> None:
        """Restore each session's own ``run`` so the model can be freed.

        ``session.run = run_with_abort`` stores the wrapper in the session's
        instance ``__dict__``, and the wrapper holds the original *bound*
        method, whose ``__self__`` is that same session. That is a reference
        cycle, so dropping ``self._model`` freed nothing until the cyclic
        collector happened to run a generation-2 pass -- a several-hundred-
        megabyte runtime stayed resident after ``close()``, which is exactly
        the symptom cancelling was supposed to fix. The wrapper also closes
        over ``self``, so the transcriber was pinned by the session too.
        """
        for session in self._wrapped_sessions:
            try:
                session.__dict__.pop("run", None)
            except Exception:  # pragma: no cover - defensive
                logger.debug(
                    "Could not restore an ONNX session's run().", exc_info=True
                )
        self._wrapped_sessions = []

    def preload_model(self) -> None:
        with self._model_lock:
            if self._model is None:
                self._model = self._load_model()

    def is_model_loaded(self) -> bool:
        return self._model is not None

    def close(self) -> None:
        # `_inference_lock` too, in the same order `transcribe_batch` takes
        # them. Unwrapping while a `recognize()` is in flight would silently
        # switch that run back to the unhooked `run`: the watchdog would keep
        # setting `terminate` on a `RunOptions` nobody passes any more, and
        # the run would finish in full with no log line -- turning the cancel
        # this class exists for back off. No caller reaches that today (every
        # close path waits for the runtime lease), but the class must not
        # depend on that.
        with self._model_lock, self._inference_lock:
            self._unwrap_cancel_hooks()
            self._model = None

    # -- transcription ----------------------------------------------------

    def transcribe_batch(self, audio_source: AudioInput) -> str:
        self._raise_if_canceled()
        waveform, sample_rate = read_local_audio(
            audio_source, check_canceled=self._raise_if_canceled
        )
        self._raise_if_canceled()

        if waveform.size == 0:
            return ""

        with self._model_lock:
            self._raise_if_canceled()
            if self._model is None:
                self._model = self._load_model()
            model = self._model

        self._emit_progress(f"Transcribing with {self.runtime_status_text()}...")
        with self._inference_lock:
            self._raise_if_canceled()
            if self._model is not model:
                # `close()` takes both locks, but this method takes them
                # *sequentially* -- it releases `_model_lock` above before
                # acquiring this one. A close landing in that gap gets both
                # uncontended and unwraps the sessions this run is about to
                # use, so the watchdog below would set `terminate` on a
                # `RunOptions` nobody passes and the run would finish in full
                # with no log line: the cancel silently off. Nothing reaches
                # that today (the runtime lease serialises every close path),
                # and this is what keeps that from being a dependency on the
                # callers.
                # A `TranscriptionError`, not a cancel. Every `close()`
                # path is serialised against this one today, so the branch is
                # defensive -- the resume-driven reset in particular cannot
                # reach this class at all, because it filters on
                # `LOCAL_WEBGPU_MODEL_SIZES`, which holds neither Parakeet nor
                # Fluid Speech Pro. What decides the type is what each one does to the
                # recording: the controller's cancel path calls
                # `_drop_request_audio`, discarding the WAV and writing no
                # overlay state, while the error path promotes the audio for
                # Retry and shows the reason. Nobody asked to stop here, so
                # losing the recording would be wrong.
                raise TranscriptionError(
                    "The local runtime was closed while this transcription "
                    "was starting. Try again."
                )
            handle = _RunAbortHandle()
            self._abort_handle = handle
            # The base method, like every other call site, but only when a
            # check is actually installed. Two things depend on that:
            # `_poll` gives up permanently on its first raise, so passing the
            # raw `_cancel_check` attribute would switch the mid-run cancel
            # off for this transcription; and `self._is_cancel_requested` is
            # never None, so passing it unconditionally made `start()`'s skip
            # unreachable and spawned a poll thread for every batch run even
            # when nothing can ever cancel it.
            watchdog = _CancelWatchdog(
                handle,
                self._is_cancel_requested if self._cancel_check is not None else None,
            )
            watchdog.start()
            try:
                text = model.recognize(  # type: ignore[attr-defined]
                    waveform,
                    sample_rate=sample_rate,
                )
            except TranscriptionCanceled:
                raise
            except Exception as exc:
                if handle.aborted:
                    # ONNX Runtime reports the abort as a generic Fail; it is a
                    # user cancel, not a transcription failure.
                    raise TranscriptionCanceled() from exc
                raise TranscriptionError(
                    f"Local transcription failed for '{self.model_size}': {exc}"
                ) from exc
            finally:
                watchdog.stop()
                self._abort_handle = None
        return str(text or "").strip()
