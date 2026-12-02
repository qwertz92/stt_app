from __future__ import annotations

import json
import logging
import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import Any

import numpy as np

from ..config import (
    AUDIO_SAMPLE_RATE,
    DEFAULT_LANGUAGE_MODE,
    DOC_MODELS_PATH,
    LOCAL_NEMOTRON_MODEL_SIZES,
    NEMOTRON_LANGUAGE_IDS,
    NEMOTRON_MODEL_SIZE,
    STREAMING_ABORT_JOIN_TIMEOUT_S,
    language_modes_for_selection,
)
from ..local_model_download import download_model_via_worker_process
from ..model_download_coordinator import run_coordinated_download
from ._pcm_audio import resample_linear
from .base import (
    AudioInput,
    ITranscriber,
    ModelNotCachedError,
    ProgressReporter,
    StreamCancellation,
    StreamingCallback,
    StreamingErrorCallback,
    TranscriptionCanceled,
    TranscriptionError,
    canceled_download_is_a_cancel,
    strip_language_tags,
)
from .local_onnx_asr import read_local_audio
from .local_webgpu_asr import resolve_cached_webgpu_model_path

logger = logging.getLogger(__name__)

_STREAM_SENTINEL = object()
_DEFAULT_CHUNK_SAMPLES = 8_960


@dataclass
class _InferenceSession:
    processor: Any
    generator: Any
    tokenizer_stream: Any
    text: str = ""


@dataclass
class _StreamResult:
    error: Exception | None = None
    final_text: str = ""


@dataclass(frozen=True)
class _StreamRun:
    """All state that belongs to one immutable stream generation."""

    generation: int
    audio_queue: queue.Queue[bytes | object]
    on_partial: StreamingCallback | None
    on_error: StreamingErrorCallback | None
    done: Future[None] = dataclass_field(default_factory=Future)
    result: _StreamResult = dataclass_field(default_factory=_StreamResult)
    cancellation: StreamCancellation = dataclass_field(
        default_factory=StreamCancellation
    )


def _default_runtime_module():
    try:
        import onnxruntime_genai as runtime  # type: ignore
    except ImportError as exc:
        raise TranscriptionError(
            "Nemotron requires ONNX Runtime GenAI 0.14.1 or newer. "
            "Install the app dependencies again and restart."
        ) from exc
    return runtime


class LocalNemotronTranscriber(ProgressReporter, ITranscriber):
    """True cache-aware Nemotron streaming through ONNX Runtime GenAI."""

    def __init__(
        self,
        model_size: str = NEMOTRON_MODEL_SIZE,
        language_mode: str = DEFAULT_LANGUAGE_MODE,
        offline_mode: bool = False,
        model_dir: str = "",
        runtime_module=None,
        provider_order: tuple[str, ...] = ("dml", "cpu"),
        use_runtime_vad: bool = False,
    ) -> None:
        if model_size not in LOCAL_NEMOTRON_MODEL_SIZES:
            raise ValueError(f"Unsupported Nemotron model '{model_size}'.")
        ProgressReporter.__init__(self)
        self.model_size = model_size
        # Needs self.model_size, so this must run after it is assigned above.
        self.set_language_mode(language_mode)
        self.offline_mode = bool(offline_mode)
        self.model_dir = str(model_dir or "").strip()
        self.provider_order = tuple(provider_order) or ("cpu",)
        self.use_runtime_vad = bool(use_runtime_vad)
        self._runtime_module = runtime_module

        self._model_lock = threading.Lock()
        self._inference_lock = threading.Lock()
        self._model = None
        self._runtime = None
        self._runtime_device = ""
        self._runtime_fallback_details: list[str] = []
        self._sample_rate = AUDIO_SAMPLE_RATE
        self._chunk_samples = _DEFAULT_CHUNK_SAMPLES

        self._stream_lock = threading.Lock()
        self._stream_active = False
        self._stream_generation = 0
        self._stream_run: _StreamRun | None = None
        self._stream_thread: threading.Thread | None = None
        self._stream_workers: dict[int, threading.Thread] = {}
        self._close_requested = False

    @property
    def runtime_device(self) -> str:
        return self._runtime_device

    @property
    def is_model_loaded(self) -> bool:
        return self._model is not None

    @property
    def runtime_details_text(self) -> str:
        if not self._runtime_fallback_details:
            return ""
        return "Fallback attempts: " + "; ".join(self._runtime_fallback_details)

    def runtime_status_text(self) -> str:
        if self._runtime_device == "dml":
            return "Nemotron ORT GenAI active on DirectML GPU."
        if self._runtime_device == "cpu":
            return "Nemotron ORT GenAI active on CPU."
        return "Nemotron ORT GenAI is not loaded yet."

    def _ensure_snapshot(self) -> Path:
        snapshot = resolve_cached_webgpu_model_path(self.model_size, self.model_dir)
        if snapshot is not None:
            return snapshot
        if self.offline_mode:
            raise ModelNotCachedError(
                f"Nemotron model '{self.model_size}' is not cached locally. "
                f"Disable Offline mode or download it first. See {DOC_MODELS_PATH}."
            )
        try:
            # Through the single slot: a cache miss here is a real download and
            # must not race the preload path or the Local tab's queue.
            with canceled_download_is_a_cancel():
                run_coordinated_download(
                    self.model_size,
                    self.model_dir,
                    lambda: download_model_via_worker_process(
                        self.model_size,
                        self.model_dir,
                        cancel_check=self._is_cancel_requested,
                    ),
                    # `_is_cancel_requested`, not the raw attribute: a check that
                    # raises must never fail the work, and the coordinator re-raises
                    # whatever escapes it.
                    cancel_check=self._is_cancel_requested,
                )
        except TranscriptionCanceled:
            raise
        except Exception as exc:
            raise TranscriptionError(
                f"Failed to download Nemotron model '{self.model_size}': {exc}"
            ) from exc
        snapshot = resolve_cached_webgpu_model_path(self.model_size, self.model_dir)
        if snapshot is None:
            raise TranscriptionError(
                f"Downloaded '{self.model_size}', but no complete INT4 snapshot "
                "was found."
            )
        return snapshot

    def _load_audio_config(self, snapshot: Path) -> None:
        try:
            raw = json.loads(
                (snapshot / "genai_config.json").read_text(encoding="utf-8")
            )
            model = raw["model"]
            self._sample_rate = int(model["sample_rate"])
            self._chunk_samples = int(model["chunk_samples"])
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise TranscriptionError(
                "Nemotron genai_config.json is missing or invalid."
            ) from exc

    def _create_config(self, runtime, snapshot: Path, provider: str):
        config = runtime.Config(str(snapshot))
        config.clear_providers()
        if provider != "cpu":
            config.append_provider(provider)
        return config

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        with self._model_lock:
            if self._model is not None:
                return self._model

            snapshot = self._ensure_snapshot()
            self._load_audio_config(snapshot)
            runtime = self._runtime_module or _default_runtime_module()
            failures: list[str] = []
            for provider in self.provider_order:
                self._raise_if_canceled()
                try:
                    self._emit_progress(
                        f"Loading Nemotron INT4 with {provider.upper()}."
                    )
                    config = self._create_config(runtime, snapshot, provider)
                    self._raise_if_canceled()
                    model = runtime.Model(config)
                except TranscriptionCanceled:
                    raise
                except Exception as exc:
                    failures.append(f"{provider}: {exc}")
                    continue
                self._runtime = runtime
                self._model = model
                self._runtime_device = provider
                self._runtime_fallback_details = failures
                self._emit_progress(self.runtime_status_text())
                return model

            detail = "; ".join(failures) or "no execution provider was attempted"
            raise TranscriptionError(f"Nemotron ORT GenAI failed to load: {detail}")

    def preload_model(self) -> None:
        self._ensure_model()

    def _normalize_language_mode(self, mode: str) -> str:
        # No ``.strip()`` here: matches this provider's pre-existing behavior,
        # where a mode with stray whitespace never matches ``supported`` below
        # and therefore always falls back to auto-detection.
        normalized = str(mode or DEFAULT_LANGUAGE_MODE).lower()
        supported = language_modes_for_selection("local", self.model_size)
        if normalized not in supported:
            normalized = DEFAULT_LANGUAGE_MODE
        return normalized

    def _language_id(self) -> int:
        return NEMOTRON_LANGUAGE_IDS.get(
            self._language_mode, NEMOTRON_LANGUAGE_IDS["auto"]
        )

    def _create_session(self) -> _InferenceSession:
        model = self._ensure_model()
        self._raise_if_canceled()
        runtime = self._runtime
        if runtime is None:
            raise TranscriptionError("Nemotron ORT GenAI runtime is unavailable.")
        processor = runtime.StreamingProcessor(model)
        self._raise_if_canceled()
        if self.use_runtime_vad:
            try:
                processor.set_option("use_vad", "true")
            except Exception:
                processor.set_option("use_vad", "false")
        else:
            processor.set_option("use_vad", "false")
        tokenizer = runtime.Tokenizer(model)
        params = runtime.GeneratorParams(model)
        self._raise_if_canceled()
        generator = runtime.Generator(model, params)
        generator.set_runtime_option("lang_id", str(self._language_id()))
        return _InferenceSession(
            processor=processor,
            generator=generator,
            tokenizer_stream=tokenizer.create_stream(),
        )

    def _decode_available(self, session: _InferenceSession) -> str:
        text = ""
        while not session.generator.is_done():
            self._raise_if_canceled()
            session.generator.generate_next_token()
            self._raise_if_canceled()
            tokens = session.generator.get_next_tokens()
            for token in tokens:
                piece = session.tokenizer_stream.decode(token)
                if piece:
                    text += str(piece)
        # In automatic-language mode this model emits its detected locale
        # inline ("<de-DE>"), and that token would be pasted into the
        # document as if it had been spoken. Stripped here, at the one point
        # where decoded pieces become transcript, so batch, live partials
        # and the final text are all covered by a single rule.
        text = strip_language_tags(text)
        # Deliberately per chunk only. A marker split across a decode
        # boundary ("<de-" then "DE>") slips through, and that is the
        # better outcome: removing it means rewriting text that was already
        # emitted to the partial callback and probably already pasted at the
        # caret, which destroys the locked prefix -- after that
        # `compute_stream_locked_prefix` can never advance again and live
        # insertion freezes for the rest of the session while the overlay
        # keeps reporting progress. A stray marker in the text is cosmetic;
        # losing the rest of the dictation is not. Rewriting the whole
        # accumulated text additionally collapsed unrelated whitespace far
        # earlier in the transcript.
        session.text += text
        return text

    def _process_samples(self, session: _InferenceSession, samples: np.ndarray) -> str:
        self._raise_if_canceled()
        inputs = session.processor.process(samples.astype(np.float32, copy=False))
        self._raise_if_canceled()
        if inputs is None:
            return ""
        session.generator.set_inputs(inputs)
        return self._decode_available(session)

    def _flush_session(self, session: _InferenceSession) -> str:
        self._raise_if_canceled()
        inputs = session.processor.flush()
        self._raise_if_canceled()
        if inputs is None:
            return ""
        session.generator.set_inputs(inputs)
        return self._decode_available(session)

    def _transcribe_samples(self, samples: np.ndarray) -> str:
        with self._inference_lock:
            self._raise_if_canceled()
            session = self._create_session()
            for offset in range(0, len(samples), self._chunk_samples):
                # One check per fixed 560 ms chunk. Without it Cancel could not
                # stop a running transcription at all: it would keep a core busy
                # and hold the single transcription worker for the whole
                # recording.
                self._raise_if_canceled()
                self._process_samples(
                    session,
                    samples[offset : offset + self._chunk_samples],
                )
            self._flush_session(session)
            return session.text.strip()

    def transcribe_batch(self, audio_source: AudioInput) -> str:
        try:
            # Before the WAV decode and before `_inference_lock`: a job
            # canceled while it waited in the queue would otherwise still
            # decode the whole recording, and could then block behind an
            # older run holding that lock.
            self._raise_if_canceled()
            samples = self._load_wav_samples(audio_source)
            self._raise_if_canceled()
            return self._transcribe_samples(samples)
        except (TranscriptionError, TranscriptionCanceled):
            raise
        except Exception as exc:
            raise TranscriptionError(f"Nemotron transcription failed: {exc}") from exc

    def start_stream(
        self,
        on_partial: StreamingCallback | None = None,
        on_error: StreamingErrorCallback | None = None,
    ) -> None:
        # Deliberately NOT loading the model here. This runs on the Qt main
        # thread (hotkey, tray, overlay), and the load can wait for the single
        # download slot another download owns, which froze the whole UI with no
        # progress and no way out. The worker loads instead and reports a
        # failure through on_error like any other streaming runtime failure.
        with self._stream_lock:
            if self._stream_active:
                raise TranscriptionError("Streaming session already active.")
            self._stream_generation += 1
            run = _StreamRun(
                generation=self._stream_generation,
                audio_queue=queue.Queue(),
                on_partial=on_partial,
                on_error=on_error,
            )
            self._stream_active = True
            self._stream_run = run
            self._close_requested = False

            def run_until_idle() -> None:
                try:
                    self._stream_worker(run)
                finally:
                    run.done.set_result(None)

            thread = threading.Thread(
                target=run_until_idle,
                name="stt_app_nemotron_stream",
                daemon=True,
            )
            self._stream_thread = thread
            self._stream_workers[run.generation] = thread
        try:
            thread.start()
        except Exception:
            # `_stream_active` was set inside the lock above, so a thread that
            # cannot start left it True for the process lifetime: every later
            # dictation was refused with "Streaming session already active",
            # and `abort_stream` -- the one recovery path -- raised
            # "cannot join thread before it is started" instead of clearing it.
            with self._stream_lock:
                self._stream_workers.pop(run.generation, None)
                if self._stream_run is run:
                    self._stream_active = False
                    self._stream_run = None
                    self._stream_thread = None
            raise

    def push_audio_chunk(
        self, chunk: bytes, *, block_timeout_s: float | None = None
    ) -> None:
        # This provider keeps no bounded queue of its own, so there is
        # nothing for a caller's wait budget to wait for.
        payload = bytes(chunk or b"")
        if not payload:
            return
        with self._stream_lock:
            run = self._stream_run if self._stream_active else None
        if run is None:
            raise TranscriptionError("Streaming session is not active.")
        run.audio_queue.put(payload)

    def stop_stream(self) -> str:
        return self.stop_stream_cancellable()

    def stop_stream_cancellable(
        self, cancel_check: Callable[[], bool] | None = None
    ) -> str:
        with self._stream_lock:
            run = self._stream_run if self._stream_active else None
            if run is None:
                raise TranscriptionError("Streaming session is not active.")
            thread = self._stream_thread
            run.cancellation.check = cancel_check
        if thread is None:
            raise TranscriptionError("Streaming session was not initialized correctly.")
        run.audio_queue.put(_STREAM_SENTINEL)
        thread.join()
        with self._stream_lock:
            error = run.result.error
            text = run.result.final_text
            self._reset_stream_fields(run)
        if isinstance(error, TranscriptionCanceled) and run.cancellation.observed:
            raise error
        if error is not None:
            raise TranscriptionError(f"Nemotron streaming failed: {error}") from error
        return text.strip()

    def abort_stream(self) -> Future[None] | None:
        with self._stream_lock:
            run = self._stream_run if self._stream_active else None
            if run is None:
                return None
            thread = self._stream_thread
            run.cancellation.abort_requested.set()
        run.audio_queue.put(_STREAM_SENTINEL)
        if thread is not None:
            thread.join(timeout=STREAMING_ABORT_JOIN_TIMEOUT_S)
        with self._stream_lock:
            self._reset_stream_fields(run)
        return run.done

    def close(self) -> None:
        self.abort_stream()
        with self._stream_lock:
            if any(thread.is_alive() for thread in self._stream_workers.values()):
                # A timed-out abort can leave inference inside native code. Its
                # model/runtime must remain alive until that retired worker
                # exits; the worker performs the deferred clear in ``finally``.
                self._close_requested = True
                return
            self._clear_runtime()

    def _clear_runtime(self) -> None:
        with self._model_lock:
            self._model = None
            self._runtime = None
            self._runtime_device = ""

    def _stream_worker(self, run: _StreamRun) -> None:
        pcm_buffer = bytearray()
        try:
            with run.cancellation.bind(self):
                # Load here rather than in start_stream: audio pushed meanwhile is
                # buffered in run.audio_queue, so nothing is lost.
                self._raise_if_canceled()
                self._ensure_model()
                with self._inference_lock:
                    session = self._create_session()
                    chunk_bytes = self._chunk_samples * 2
                    while True:
                        if run.cancellation.abort_requested.is_set():
                            return
                        self._raise_if_canceled()
                        item = run.audio_queue.get()
                        if item is _STREAM_SENTINEL:
                            break
                        pcm_buffer.extend(item)
                        while len(pcm_buffer) >= chunk_bytes:
                            if run.cancellation.abort_requested.is_set():
                                return
                            payload = bytes(pcm_buffer[:chunk_bytes])
                            del pcm_buffer[:chunk_bytes]
                            self._process_stream_pcm(session, payload, run)

                    if run.cancellation.abort_requested.is_set():
                        return
                    if pcm_buffer:
                        self._process_stream_pcm(session, bytes(pcm_buffer), run)
                    self._flush_session(session)
                    run.result.final_text = session.text
        except Exception as exc:
            run.result.error = exc
            if isinstance(exc, TranscriptionCanceled) and run.cancellation.observed:
                return
            callback = run.on_error
            if run.cancellation.abort_requested.is_set():
                # The two exits above already return silently for an aborted
                # run; this arm was the one that did not. A caller that
                # aborted has torn its own session down and no longer owns the
                # callback, and in the controller that late error carried no
                # session identity -- it was read as the live session's and
                # tore down whatever recording the user had started since.
                # The failure stays on `run.result.error` for anyone still
                # holding the run.
                logger.info("Nemotron streaming worker failed after an abort: %s", exc)
            elif callback is not None:
                try:
                    callback(f"Nemotron streaming failed: {exc}")
                except Exception:
                    pass
        finally:
            with self._stream_lock:
                self._stream_workers.pop(run.generation, None)
                if self._close_requested and not self._stream_workers:
                    self._close_requested = False
                    # Keep the stream lock through the clear so a new stream
                    # cannot adopt the soon-to-be-retired model in between the
                    # decision and the actual teardown.
                    self._clear_runtime()

    def _process_stream_pcm(
        self,
        session: _InferenceSession,
        pcm_bytes: bytes,
        run: _StreamRun,
    ) -> None:
        usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
        if usable <= 0:
            return
        samples = (
            np.frombuffer(pcm_bytes[:usable], dtype="<i2").astype(np.float32) / 32768.0
        )
        piece = self._process_samples(session, samples)
        self._raise_if_canceled()
        if not piece or run.cancellation.abort_requested.is_set():
            return
        callback = run.on_partial
        text = session.text.strip()
        if callback is not None and text:
            try:
                callback(text)
            except Exception:
                pass

    def _reset_stream_fields(self, run: _StreamRun) -> None:
        if self._stream_run is not run:
            return
        self._stream_active = False
        self._stream_run = None
        self._stream_thread = None

    def _load_wav_samples(self, audio_source: AudioInput) -> np.ndarray:
        samples, sample_rate = read_local_audio(
            audio_source,
            target_rate=self._sample_rate,
            allow_raw_pcm=False,
            check_canceled=self._raise_if_canceled,
        )
        return resample_linear(samples, sample_rate, self._sample_rate)
