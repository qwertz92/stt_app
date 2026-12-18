from __future__ import annotations

import csv
import dataclasses
import io
import logging
import math
import statistics
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import local_runtime_support
from .benchmark_environment import (
    CPU_CLOCK_EXPORT_HEADERS,
    POWER_EXPORT_FIELDS,
    BenchmarkEnvironment,
    CpuClockReading,
    combine_cpu_clock_readings,
    cpu_clock_export_values,
    open_cpu_clock_monitor,
    text_or_empty,
)
from .config import (
    DEFAULT_LANGUAGE_MODE,
    DEVICE_AWARE_LOCAL_MODELS,
    FASTER_WHISPER_MODEL_SIZES,
    LOCAL_GRANITE_CTC_MODEL_SIZES,
    LOCAL_MODEL_RUNTIME,
    LOCAL_NEMOTRON_MODEL_SIZES,
    LOCAL_ONNX_ASR_MODEL_SIZES,
    LOCAL_ONNX_MODEL_PRECISION,
    LOCAL_WEBGPU_BENCHMARK_DEVICE_GROUPS,
    MEASURED_DEVICE_MIN_GAIN,
    language_modes_for_selection,
    nemotron_provider_order,
    onnx_auto_device_order,
)
from .csv_safety import export_safe_text, spreadsheet_safe_mapping
from .persistence import atomic_write_bytes


class BenchmarkCancelled(RuntimeError):
    """Raised when a benchmark run is canceled between measurable steps."""


_LOGGER = logging.getLogger(__name__)


def exception_reason(exc: BaseException) -> str:
    """Keep the exception type when there is no readable message."""
    message = str(exc)
    return message if message.strip() else type(exc).__name__


def _raise_if_canceled(cancel_check: Callable[[], bool] | None) -> None:
    if cancel_check is not None and cancel_check():
        raise BenchmarkCancelled("Benchmark canceled.")


def _audio_duration_seconds(path: Path) -> float | None:
    from .transcriber._audio_decode import audio_duration_seconds

    return audio_duration_seconds(path)


def _safe_float(value: Any, default: float = math.nan) -> float:
    # A boolean is refused like `safe_int` and `_coerce_run_field` refuse it:
    # `float(True)` is 1.0, and a `download_seconds: true` read as a download
    # of 1.00 s that nobody measured.
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except Exception:
        return default


def _format_seconds(value: float) -> str:
    if not math.isfinite(value):
        return "-"
    return f"{value:.2f}s"


def _format_number(value: float, digits: int = 3) -> str:
    if not math.isfinite(value):
        return "-"
    return f"{value:.{digits}f}"


def _finite_or_none(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _mean_of_measurements(values: Iterable[float]) -> float:
    measured = [value for value in values if math.isfinite(value)]
    return statistics.mean(measured) if measured else math.nan


def normalize_benchmark_language(language: str | None) -> str | None:
    hint = (language or "").strip()
    return hint if hint and hint.lower() != DEFAULT_LANGUAGE_MODE else None


def normalize_webgpu_benchmark_devices(
    value: str | list[str] | tuple[str, ...] | None,
) -> list[str]:
    if value is None:
        return ["auto"]
    if isinstance(value, str):
        if value in LOCAL_WEBGPU_BENCHMARK_DEVICE_GROUPS:
            return list(LOCAL_WEBGPU_BENCHMARK_DEVICE_GROUPS[value])
        raw_items = value.split(",")
    else:
        raw_items = list(value)

    devices: list[str] = []
    for item in raw_items:
        device = str(item or "").strip().lower()
        if not device:
            continue
        if device in LOCAL_WEBGPU_BENCHMARK_DEVICE_GROUPS:
            for grouped_device in LOCAL_WEBGPU_BENCHMARK_DEVICE_GROUPS[device]:
                if grouped_device not in devices:
                    devices.append(grouped_device)
            continue
        if device not in {"auto", "gpu", "cpu", "dml", "webgpu"}:
            raise ValueError(
                "Unsupported ONNX device target "
                f"'{device}'. Use auto, gpu, cpu, dml, webgpu, 'gpu,cpu', or all."
            )
        if device not in devices:
            devices.append(device)
    return devices or ["auto"]


@dataclass
class BenchmarkRun:
    run_index: int
    seconds: float
    audio_duration_seconds: float
    real_time_factor: float
    transcript_chars: int
    transcript_words: int
    detected_language: str
    language_probability: float
    # Keep the actual model output so benchmarks can compare recognition
    # quality as well as speed.  The default preserves compatibility with
    # history written before transcript capture was introduced.
    transcript: str = ""


@dataclass
class BenchmarkCase:
    model: str
    device: str
    compute_type: str
    download_seconds: float
    load_seconds: float
    runs: list[BenchmarkRun]
    error: str | None = None
    runtime_details: str = ""
    # What the case was asked to run on and with; `device` and
    # `compute_type` are what the runtime really used. Empty in a case stored
    # before the request was recorded, which then shows what it stored.
    requested_device: str = ""
    requested_compute_type: str = ""
    # The clock the CPU ran at while the case executed (load included).
    cpu_clock: CpuClockReading = field(default_factory=CpuClockReading)

    @property
    def avg_seconds(self) -> float:
        return _mean_of_measurements(run.seconds for run in self.runs)

    @property
    def avg_rtf(self) -> float:
        return _mean_of_measurements(run.real_time_factor for run in self.runs)

    @property
    def stdev_seconds(self) -> float:
        measured = [run.seconds for run in self.runs if math.isfinite(run.seconds)]
        if len(measured) < 2:
            return math.nan
        return statistics.pstdev(measured)


def _run_from_dict(data: dict[str, Any]) -> BenchmarkRun:
    """Drop fields this build does not declare instead of dying on them.

    `BenchmarkRun(**entry)` raises `TypeError` for one unexpected key,
    and `%APPDATA%` is shared between builds -- `transcript` itself was
    added to this dataclass later, so the same edit read the other way
    round is a newer build's field reaching an older one. That TypeError
    escaped `benchmark_history`'s `except ValueError`, so the store's
    backup recovery never ran and `SettingsDialog.__init__` -- which
    calls `recent_entries` with no guard -- could not build at all.
    """
    return BenchmarkRun(
        **{
            field.name: _coerce_run_field(field.type, data.get(field.name))
            for field in dataclasses.fields(BenchmarkRun)
        }
    )


_RUN_FIELD_EMPTY: dict[str, Any] = {"float": math.nan, "int": 0, "str": ""}
# A count past a signed 64-bit integer is not a count -- and `float()` of an
# int past the double range raises OverflowError rather than answering inf,
# which a 401-digit `seconds` in a hand-edited file turned into a crash.
_INT_FIELD_LIMIT = 2**63 - 1


def _coerce_run_field(annotation: object, value: Any) -> Any:
    """A `null`, a missing key or a value of another type becomes the field's
    empty value: NaN, 0 or "".

    Every reader of a run assumed its declared types -- `avg_rtf` summed the
    factor, the history list formatted it -- and a hand-edited `null` raised
    `TypeError` in the first of them, which for the settings dialog is its
    own constructor. `field.type` is the annotation's text under
    `from __future__ import annotations`.
    """
    kind = (
        annotation
        if isinstance(annotation, str)
        else getattr(annotation, "__name__", "")
    )
    if isinstance(value, bool):
        return _RUN_FIELD_EMPTY.get(kind, value)
    if kind == "float":
        if not isinstance(value, (int, float)):
            return math.nan
        try:
            return float(value)
        except OverflowError:
            return math.nan
    if kind == "int":
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, int) and abs(value) <= _INT_FIELD_LIMIT:
            return value
        return 0
    if kind == "str":
        return text_or_empty(value)
    return value


def _error_text(value: Any, *, has_runs: bool) -> str | None:
    """A case's error is text or nothing.

    The results table hands it to a tooltip, which takes a string only, so
    a hand-edited number raised TypeError while the stored run was being
    shown. Old workers also serialized a message-less exception as an
    empty string with zero runs. The exception type cannot be recovered.
    """
    if value is None or value is False:
        return None
    if isinstance(value, str) and not value.strip():
        return None if has_runs else "Benchmark case failed."
    return value if isinstance(value, str) else str(value)


def _case_from_dict(data: dict[str, Any]) -> BenchmarkCase:
    raw_runs = data.get("runs")
    runs = [
        _run_from_dict(entry)
        for entry in (raw_runs if isinstance(raw_runs, list) else [])
        if isinstance(entry, dict)
    ]
    error = _error_text(data.get("error"), has_runs=bool(runs))
    device = text_or_empty(data.get("device"))
    compute_type = text_or_empty(data.get("compute_type"))
    requested_device = text_or_empty(data.get("requested_device"))
    requested_compute_type = text_or_empty(data.get("requested_compute_type"))
    if error is not None and not runs:
        # Older failed cases stored their request in the effective fields.
        requested_device = requested_device or device
        requested_compute_type = requested_compute_type or compute_type
        device = compute_type = ""
    return BenchmarkCase(
        model=text_or_empty(data.get("model")),
        device=device,
        compute_type=compute_type,
        download_seconds=_safe_float(data.get("download_seconds"), default=0.0),
        load_seconds=_safe_float(data.get("load_seconds"), default=math.nan),
        runs=runs,
        error=error,
        runtime_details=text_or_empty(data.get("runtime_details")),
        requested_device=requested_device,
        requested_compute_type=requested_compute_type,
        cpu_clock=CpuClockReading.from_dict(data.get("cpu_clock")),
    )


def benchmark_compute_type_label(requested: str, used: str) -> str:
    """The one compute type a case shows: what really ran, under the
    requested name where the runtime only named the same thing more exactly
    (CTranslate2 loads `int8` as `int8_float32` on a CPU, `int8_float16` on
    a GPU). Never both: an arrow widened the results table mid-run."""
    if requested and used.startswith(f"{requested}_"):
        return requested
    return used or requested


# A device answer that names no single device: no note can compare it.
_UNNAMED_DEVICES = frozenset({"", "auto", "mixed"})
# A request that leaves the choice to the runtime.
_OPEN_DEVICE_REQUESTS = frozenset({"", "auto"})
_OPEN_COMPUTE_REQUESTS = frozenset({"", "auto", "default"})


def benchmark_request_note(case: BenchmarkCase) -> str:
    """Words for an explicit request the runtime did not honour, or "".

    "asked for webgpu, ran on cpu"; "asked for float16, ran as float32".
    `auto` is no promise, so resolving it is never a note, and neither is a
    `gpu` request that ran on any GPU. The case's Status (tooltip and the
    Run Benchmark window's case list), the Transcripts line and the text
    summary say it; the Device and Compute cells show one value.
    """
    notes: list[str] = []
    requested, used = case.requested_device, case.device
    if (
        requested not in _OPEN_DEVICE_REQUESTS
        and used not in _UNNAMED_DEVICES
        and used != requested
        and not (requested == "gpu" and used != "cpu")
    ):
        notes.append(f"asked for {requested}, ran on {used}")
    requested_compute = case.requested_compute_type
    if (
        requested_compute not in _OPEN_COMPUTE_REQUESTS
        and case.compute_type
        and benchmark_compute_type_label(requested_compute, case.compute_type)
        != requested_compute
    ):
        notes.append(f"asked for {requested_compute}, ran as {case.compute_type}")
    return "; ".join(notes)


# Export columns added after every column earlier exports had, so a reader's
# column positions stay and `device` / `compute_type` keep meaning the request.
BENCHMARK_APPENDED_EXPORT_HEADERS = (
    "device_used",
    "compute_type_used",
    *CPU_CLOCK_EXPORT_HEADERS,
    *(f"environment_{name}" for name in POWER_EXPORT_FIELDS),
    "environment_cpu_core_types",
    "environment_gpu_adapter_details",
)


def benchmark_export_request(case: BenchmarkCase) -> tuple[str, str]:
    """The `device` and `compute_type` export cells: what was asked for. A
    case stored before requests were recorded keeps what it stored."""
    return (
        case.requested_device or case.device,
        case.requested_compute_type or case.compute_type,
    )


def benchmark_appended_export_values(
    case: BenchmarkCase, environment: BenchmarkEnvironment | None
) -> list[Any]:
    """One row's cells for `BENCHMARK_APPENDED_EXPORT_HEADERS`. What ran is
    empty where nothing is known: a failed case, or one stored before the
    request was recorded (its one device may be either)."""
    known = case.error is None and bool(
        case.requested_device or case.requested_compute_type
    )
    return [
        case.device if known else "",
        case.compute_type if known else "",
        *cpu_clock_export_values(case.cpu_clock),
        *(
            getattr(environment, name) if environment is not None else ""
            for name in POWER_EXPORT_FIELDS
        ),
        environment.cpu_core_types if environment is not None else "",
        " | ".join(environment.gpu_details_labels()) if environment is not None else "",
    ]


def benchmark_run_cpu_clock(cases: list[BenchmarkCase]) -> CpuClockReading:
    """The run's clock: finished cases only (a failed one stores none),
    weighted by how long each executed."""
    return combine_cpu_clock_readings(
        case.cpu_clock for case in cases if case.error is None
    )


def _run_case(
    *,
    audio_path: Path,
    model_name: str,
    device: str,
    compute_type: str,
    runs: int,
    beam_size: int,
    language: str | None,
    vad_filter: bool,
    warmup: bool,
    threads: int,
    model_dir: str = "",
    download_seconds: float = 0.0,
    progress_callback: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> BenchmarkCase:
    # The reason, not a bare "No module named 'ctranslate2'": the benchmark
    # lists every model, and on a platform without that runtime the case row
    # is where the user reads why the Whisper models did not run.
    reason = local_runtime_support.unavailable_reason(model_name)
    if reason:
        raise RuntimeError(reason)

    from .transcriber.base import ModelNotCachedError
    from .transcriber.local_faster_whisper import resolve_cached_whisper_snapshot

    _raise_if_canceled(cancel_check)
    snapshot = resolve_cached_whisper_snapshot(model_name, model_dir)
    if snapshot is None:
        raise ModelNotCachedError(
            f"Whisper model '{model_name}' is not cached locally. "
            "Download the model before benchmarking."
        )
    from faster_whisper import WhisperModel

    total_steps = runs + (1 if warmup else 0)
    step = 0

    if progress_callback is not None:
        progress_callback("Loading model...")
    model_start = time.perf_counter()
    model_kwargs: dict[str, Any] = {
        "device": device,
        "compute_type": compute_type,
        "cpu_threads": threads if threads > 0 else 0,
        "local_files_only": True,
    }
    model = WhisperModel(str(snapshot.absolute()), **model_kwargs)
    load_seconds = time.perf_counter() - model_start
    # CTranslate2's own answer: `auto` resolved to a device, and the compute
    # type it really runs (on a CPU, int8 is int8_float32: int8 weights with
    # float32 activations; an explicit float16 fails to load there instead).
    runtime_model = getattr(model, "model", None)
    resolved_device = str(getattr(runtime_model, "device", "") or device)
    resolved_compute_type = str(
        getattr(runtime_model, "compute_type", "") or compute_type
    )
    _raise_if_canceled(cancel_check)

    if progress_callback is not None:
        progress_callback(
            f"Model loaded on {resolved_device} ({_format_seconds(load_seconds)})"
        )

    if warmup:
        step += 1
        _raise_if_canceled(cancel_check)
        if progress_callback is not None:
            progress_callback(f"[{step}/{total_steps}] Warmup transcription...")
        warm_segments, _ = model.transcribe(
            str(audio_path),
            language=language,
            beam_size=beam_size,
            vad_filter=vad_filter,
        )
        list(warm_segments)

    duration_hint = _audio_duration_seconds(audio_path) or math.nan

    all_runs: list[BenchmarkRun] = []
    for run_index in range(1, runs + 1):
        step += 1
        _raise_if_canceled(cancel_check)
        if progress_callback is not None:
            progress_callback(
                f"[{step}/{total_steps}] {model_name}: run {run_index}/{runs}..."
            )
        started = time.perf_counter()
        segments, info = model.transcribe(
            str(audio_path),
            language=language,
            beam_size=beam_size,
            vad_filter=vad_filter,
        )
        pieces: list[str] = []
        for segment in segments:
            # `segments` is a generator: decoding happens as it is consumed,
            # so this is the same granularity the app's own faster-whisper
            # cancel has. Without it a single long recording is uninterruptible
            # even though the run loop above polls between runs.
            _raise_if_canceled(cancel_check)
            text = getattr(segment, "text", "")
            if text:
                stripped = str(text).strip()
                if stripped:
                    pieces.append(stripped)
        elapsed = time.perf_counter() - started

        transcript = " ".join(pieces).strip()
        transcript_words = len([piece for piece in transcript.split(" ") if piece])
        duration_seconds = _safe_float(
            getattr(info, "duration", duration_hint),
            default=duration_hint,
        )
        rtf = elapsed / duration_seconds if duration_seconds > 0 else math.nan

        all_runs.append(
            BenchmarkRun(
                run_index=run_index,
                seconds=elapsed,
                audio_duration_seconds=duration_seconds,
                real_time_factor=rtf,
                transcript_chars=len(transcript),
                transcript_words=transcript_words,
                detected_language=str(getattr(info, "language", "")),
                language_probability=_safe_float(
                    getattr(info, "language_probability", math.nan)
                ),
                transcript=transcript,
            )
        )

    return BenchmarkCase(
        model=model_name,
        device=resolved_device,
        compute_type=resolved_compute_type,
        download_seconds=download_seconds,
        load_seconds=load_seconds,
        runs=all_runs,
    )


def _run_onnx_case(
    *,
    audio_path: Path,
    model_name: str,
    runs: int,
    language: str | None,
    warmup: bool,
    device: str = "auto",
    vad_filter: bool = False,
    model_dir: str = "",
    offline_mode: bool = False,
    progress_callback: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> BenchmarkCase:
    from .transcriber.local_granite_ctc import LocalGraniteCtcTranscriber
    from .transcriber.local_nemotron import LocalNemotronTranscriber
    from .transcriber.local_onnx_asr import LocalOnnxAsrTranscriber
    from .transcriber.local_webgpu_asr import (
        _RUNTIME_DEVICE_LABELS,
        LocalOnnxWebGpuTranscriber,
    )

    total_steps = runs + (1 if warmup else 0)
    step = 0
    # Each transcriber owns its Auto behavior, including Cohere's specific
    # fallback when its runtime requires a language argument.
    language_mode = language or DEFAULT_LANGUAGE_MODE

    _raise_if_canceled(cancel_check)
    if progress_callback is not None:
        progress_callback("Loading local ONNX model...")
    model_start = time.perf_counter()
    if model_name in LOCAL_NEMOTRON_MODEL_SIZES:
        provider_order = nemotron_provider_order(device)
        transcriber = LocalNemotronTranscriber(
            model_size=model_name,
            language_mode=language_mode,
            provider_order=provider_order,
            use_runtime_vad=vad_filter,
            model_dir=model_dir,
            offline_mode=offline_mode,
        )
    elif model_name in LOCAL_ONNX_ASR_MODEL_SIZES:
        # CPU-only runtime: the device policy does not apply, and Parakeet
        # normalizes any language to its single supported mode itself.
        transcriber = LocalOnnxAsrTranscriber(
            model_size=model_name,
            language_mode=language_mode,
            model_dir=model_dir,
            offline_mode=offline_mode,
        )
    elif model_name in LOCAL_GRANITE_CTC_MODEL_SIZES:
        # Also CPU-only, and with no language input: it normalizes any
        # language to its single supported mode itself, as Parakeet does.
        transcriber = LocalGraniteCtcTranscriber(
            model_size=model_name,
            language_mode=language_mode,
            model_dir=model_dir,
            offline_mode=offline_mode,
        )
    else:
        transcriber = LocalOnnxWebGpuTranscriber(
            model_size=model_name,
            language_mode=language_mode,
            device=device,
            model_dir=model_dir,
            offline_mode=offline_mode,
        )
    # `_raise_if_canceled` only polls between measurable steps, so before this
    # the load itself was uninterruptible: an uncached model downloads from the
    # transcriber's own load path and waits on the machine-wide slot, and the
    # inference below is one blocking call. In the app a cancel kills the whole
    # worker process, but `run_benchmark_cases` is also called in-process by
    # the CLI, where nothing else could stop it.
    #
    # Installed inside the `try`, so a setter that raises still reaches the
    # `close()` below instead of leaking a constructed runtime.
    set_cancel = getattr(transcriber, "set_cancel_check", None)
    try:
        if callable(set_cancel) and cancel_check is not None:
            set_cancel(cancel_check)
        transcriber.preload_model()
        load_seconds = time.perf_counter() - model_start
        _raise_if_canceled(cancel_check)
        runtime_device = transcriber.runtime_device or "auto"
        final_runtime_device = runtime_device
        runtime_details = str(getattr(transcriber, "runtime_details_text", "") or "")

        if progress_callback is not None:
            progress_callback(
                f"Model loaded on {runtime_device} ({_format_seconds(load_seconds)})"
            )

        if warmup:
            step += 1
            _raise_if_canceled(cancel_check)
            if progress_callback is not None:
                progress_callback(f"[{step}/{total_steps}] Warmup transcription...")
            transcriber.transcribe_batch(audio_path)
            final_runtime_device = transcriber.runtime_device or final_runtime_device
            runtime_details = str(
                getattr(transcriber, "runtime_details_text", "") or runtime_details
            )

        duration_hint = _audio_duration_seconds(audio_path) or math.nan

        all_runs: list[BenchmarkRun] = []
        measured_devices: set[str] = set()
        for run_index in range(1, runs + 1):
            step += 1
            _raise_if_canceled(cancel_check)
            if progress_callback is not None:
                progress_callback(
                    f"[{step}/{total_steps}] {model_name}: run {run_index}/{runs}..."
                )
            # The WebGPU runner can close its child after a CPU fallback.
            # Reload before measuring to observe the new starting device and
            # keep model startup separate from transcription latency.
            if not getattr(transcriber, "is_model_loaded", True):
                transcriber.preload_model()
            device_before = transcriber.runtime_device
            started = time.perf_counter()
            transcript = transcriber.transcribe_batch(audio_path)
            elapsed = time.perf_counter() - started
            device_after = transcriber.runtime_device
            final_runtime_device = device_after or final_runtime_device
            measured_devices.update(
                device for device in (device_before, device_after) if device
            )
            runtime_details = str(
                getattr(transcriber, "runtime_details_text", "") or runtime_details
            )

            transcript_words = len([piece for piece in transcript.split(" ") if piece])
            rtf = elapsed / duration_hint if duration_hint > 0 else math.nan

            all_runs.append(
                BenchmarkRun(
                    run_index=run_index,
                    seconds=elapsed,
                    audio_duration_seconds=duration_hint,
                    real_time_factor=rtf,
                    transcript_chars=len(transcript),
                    transcript_words=transcript_words,
                    detected_language="",
                    language_probability=math.nan,
                    transcript=str(transcript or "").strip(),
                )
            )
    finally:
        if callable(set_cancel) and cancel_check is not None:
            try:
                set_cancel(None)
            except Exception:
                # Never let the cleanup call swallow `close()`: the runtime is
                # the expensive thing here, and an unclosed one keeps a model
                # -- or, for the Node runtime, a child process -- alive for
                # the rest of the benchmark.
                _LOGGER.exception("Failed to clear the benchmark cancel hook")
        transcriber.close()

    if len(measured_devices) > 1:
        final_runtime_device = "mixed"
        devices = ", ".join(
            sorted(
                _RUNTIME_DEVICE_LABELS.get(device, device)
                for device in measured_devices
            )
        )
        device_details = f"Measured on multiple devices: {devices}."
        runtime_details = "\n".join(filter(None, (runtime_details, device_details)))

    return BenchmarkCase(
        model=model_name,
        device=final_runtime_device,
        compute_type=f"onnx-{LOCAL_ONNX_MODEL_PRECISION.get(model_name, 'q4')}",
        download_seconds=0.0,
        load_seconds=load_seconds,
        runs=all_runs,
        runtime_details=runtime_details,
    )


def _run_webgpu_case(**kwargs) -> BenchmarkCase:
    """Compatibility entry point for existing WebGPU benchmark callers."""
    return _run_onnx_case(**kwargs)


def benchmark_option_applies(option: str, model_name: str) -> bool:
    """Whether a Run option of the dialog changes how *model_name* is run.

    Read from the two case runners: `_run_case` (faster-whisper) passes the
    compute type, the beam size and VAD; `_run_onnx_case` passes the device to
    the device-aware models only (`benchmark_device_targets`), VAD to
    Nemotron only, and the language to every model, of which only those with
    more than Auto act on it. Runs and warm-up reach every model and are not
    asked about.
    """
    if option in {"compute_type", "beam_size"}:
        return model_name in FASTER_WHISPER_MODEL_SIZES
    if option == "onnx_device":
        return model_name in DEVICE_AWARE_LOCAL_MODELS
    if option == "vad_filter":
        return (
            model_name in FASTER_WHISPER_MODEL_SIZES
            or model_name in LOCAL_NEMOTRON_MODEL_SIZES
        )
    if option == "language":
        return len(language_modes_for_selection("local", model_name)) > 1
    raise ValueError(f"Unknown benchmark option '{option}'.")


def benchmark_device_targets(
    runtime: str,
    requested: list[str],
    fallback_device: str,
) -> list[str]:
    """Device targets to measure for one model.

    ONNX/WebGPU models run once per requested target. Nemotron sits in the same
    ONNX Device picker in Settings, so it has to be measurable on a pinned
    device too — otherwise the General tab offers a choice the benchmark can
    never compare, and "All explicit targets" silently measured it on `auto`
    only. It runs on ONNX Runtime GenAI, which has no WebGPU provider, so
    several requested targets resolve to the same provider order; each is
    renamed to what it will actually run on and duplicates are dropped, because
    reporting one configuration twice under two names is worse than not
    offering it.
    """
    if runtime == "onnx-webgpu":
        return list(requested)
    if runtime != "onnxruntime-genai":
        return [fallback_device]
    targets: list[str] = []
    for target in requested:
        order = nemotron_provider_order(target)
        resolved = "auto" if len(order) > 1 else order[0]
        if resolved not in targets:
            targets.append(resolved)
    return targets or [fallback_device]


def _device_measurements(
    cases: list[BenchmarkCase],
) -> tuple[dict[str, dict[str, float]], dict[str, int]]:
    """Per device-aware model: its best mean RTF per device, and its case count.

    A case counts as a measurement only when it finished (an error case stores
    the *requested* target, not a resolved device, and measured nothing), has
    runs, produced a usable real-time factor, and resolved onto a device that
    model's own `auto` chain can actually reach. The count includes the cases
    that did not, because it says how many targets the run *tried*.
    """
    measured_by_model: dict[str, dict[str, float]] = {}
    attempts: dict[str, int] = {}
    for case in cases:
        model = getattr(case, "model", "")
        reachable = onnx_auto_device_order(model)
        if not reachable:
            continue
        attempts[model] = attempts.get(model, 0) + 1
        if case.error is not None or not case.runs:
            continue
        device = str(getattr(case, "device", "") or "").strip().lower()
        if device not in reachable:
            continue
        rtf = _safe_float(case.avg_rtf)
        if not math.isfinite(rtf) or rtf <= 0:
            continue
        measured = measured_by_model.setdefault(model, {})
        # The lowest of several cases on one device: a GPU busy on the first
        # pass or a cold cache says what happened, not what the device can do.
        measured[device] = min(measured.get(device, math.inf), rtf)
    return measured_by_model, attempts


def measured_fastest_devices(
    cases: list[BenchmarkCase],
    current: dict[str, str] | None = None,
) -> dict[str, str]:
    """Per device-aware model, the device this run measured as fastest.

    Pure, and deliberately conservative: the answer is written into
    `settings.json` and decides which device `auto` loads that model on, so a
    model this run cannot compare yields nothing at all rather than a guess.
    Fewer than two measured devices (`_device_measurements`) is no comparison.

    The winner is the fastest device only when it beat the incumbent by at
    least `MEASURED_DEVICE_MIN_GAIN`; otherwise the incumbent stands, because
    reordering costs a full model reload and run-to-run noise is a few percent.
    The incumbent is the device `auto` starts with *today*: the one ``current``
    stores for the model when this run measured it, else the first device of
    the default order that was measured. Judged against the default alone, a
    second run that found the stored device ahead by less than the band moved
    `auto` back to the device its own numbers called slower, and the run after
    it could move it forth again.
    """
    measured_by_model, _attempts = _device_measurements(cases)
    fastest: dict[str, str] = {}
    for model, measured in measured_by_model.items():
        if len(measured) < 2:
            continue
        stored = str((current or {}).get(model, "") or "").strip().lower()
        incumbent = (
            stored
            if stored in measured
            else next(
                (
                    device
                    for device in onnx_auto_device_order(model)
                    if device in measured
                ),
                "",
            )
        )
        if not incumbent:
            continue
        winner = min(measured, key=lambda device: measured[device])
        if measured[winner] > measured[incumbent] * (1.0 - MEASURED_DEVICE_MIN_GAIN):
            winner = incumbent
        fastest[model] = winner
    return fastest


def uncomparable_device_models(
    cases: list[BenchmarkCase],
) -> dict[str, tuple[str, ...]]:
    """Models this run tried on several targets and measured on fewer than two.

    The value is what *was* measured, in the model's own chain order, and empty
    when nothing was. This is the machine whose GPU targets all fail: the run
    the note under the picker asks for ends with one error case and one CPU
    case, `measured_fastest_devices` rightly stores nothing, and without this
    the user is never told why nothing changed. A model with a single case is
    left out -- nobody asked for a comparison there.
    """
    measured_by_model, attempts = _device_measurements(cases)
    uncomparable: dict[str, tuple[str, ...]] = {}
    for model, count in attempts.items():
        measured = measured_by_model.get(model, {})
        if count < 2 or len(measured) >= 2:
            continue
        uncomparable[model] = tuple(
            device for device in onnx_auto_device_order(model) if device in measured
        )
    return uncomparable


@dataclass(frozen=True)
class PlannedBenchmarkCase:
    """One case a benchmark run will measure, before it is measured."""

    model: str
    device_target: str
    display_compute_type: str
    # Where the case will run, when that is known before loading
    # (`local_runtime_support.expected_device`); else `device_target`.
    expected_device: str = ""


def planned_benchmark_cases(
    model_names: list[str],
    webgpu_devices: str | list[str] | tuple[str, ...] | None,
    device: str,
    compute_type: str,
) -> list[PlannedBenchmarkCase]:
    """The exact sequence of cases `run_benchmark_cases` will iterate.

    The runner iterates this list, so the Run Benchmark window can show the
    same plan before a run starts and there is one description of what a
    selection means. Unsupported device targets raise here, which is where
    `run_benchmark_cases` raised them before -- ahead of the first case.
    """
    webgpu_device_targets = normalize_webgpu_benchmark_devices(webgpu_devices)
    planned: list[PlannedBenchmarkCase] = []
    for model_name in model_names:
        runtime = LOCAL_MODEL_RUNTIME.get(model_name, "")
        requested = webgpu_device_targets
        if runtime == "onnxruntime-genai" and webgpu_devices is None:
            requested = [device]
        display_compute_type = (
            f"onnx-{LOCAL_ONNX_MODEL_PRECISION.get(model_name, 'q4')}"
            if runtime
            in {"onnx-webgpu", "onnxruntime-genai", "onnx-asr", "granite-ctc"}
            else compute_type
        )
        planned.extend(
            PlannedBenchmarkCase(
                model=model_name,
                device_target=device_target,
                display_compute_type=display_compute_type,
                expected_device=local_runtime_support.expected_device(
                    model_name, device_target
                ),
            )
            for device_target in benchmark_device_targets(runtime, requested, device)
        )
    return planned


def run_benchmark_cases(
    *,
    audio_path: str | Path,
    model_names: list[str],
    device: str = "auto",
    compute_type: str = "int8",
    runs: int = 1,
    beam_size: int = 5,
    language: str | None = None,
    vad_filter: bool = False,
    warmup: bool = False,
    threads: int = 0,
    model_dir: str = "",
    webgpu_devices: str | list[str] | tuple[str, ...] | None = None,
    offline_mode: bool = False,
    progress_callback: Callable[[str], None] | None = None,
    case_callback: Callable[[BenchmarkCase], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> list[BenchmarkCase]:
    # Function-local. It was originally written this way because
    # `stt_app.transcriber.__init__` imported all seven remote providers, and
    # at module scope that reached the download and inventory-scan workers,
    # which exist precisely to stay cheap. The package resolves its names
    # lazily now, so the saving is much smaller -- `base` pulls only stdlib
    # plus `config` -- and this stays function-local only to keep the module
    # importable without touching the transcriber package at all.
    from .transcriber.base import TranscriptionCanceled

    language = normalize_benchmark_language(language)
    path = Path(audio_path)
    cases: list[BenchmarkCase] = []
    planned = planned_benchmark_cases(model_names, webgpu_devices, device, compute_type)
    total_cases = len(planned)
    # Opened before the first case so its cost (0.47 s measured) lands in no
    # measured span; an inert monitor where the counter cannot be read.
    clock_monitor = open_cpu_clock_monitor()
    try:
        for case_index, planned_case in enumerate(planned, start=1):
            _raise_if_canceled(cancel_check)
            model_name = planned_case.model
            device_target = planned_case.device_target
            display_compute_type = planned_case.display_compute_type
            runtime = LOCAL_MODEL_RUNTIME.get(model_name, "")
            if progress_callback is not None:
                progress_callback(
                    f"[Case {case_index}/{total_cases}] "
                    f"{model_name} ({device_target}/{display_compute_type})"
                )
            clock_monitor.begin()
            try:
                if runtime == "faster-whisper":
                    case = _run_case(
                        audio_path=path,
                        model_name=model_name,
                        device=device_target,
                        compute_type=compute_type,
                        runs=runs,
                        beam_size=beam_size,
                        language=language,
                        vad_filter=vad_filter,
                        warmup=warmup,
                        threads=threads,
                        model_dir=model_dir,
                        progress_callback=progress_callback,
                        cancel_check=cancel_check,
                    )
                elif runtime == "onnx-webgpu":
                    case = _run_webgpu_case(
                        audio_path=path,
                        model_name=model_name,
                        runs=runs,
                        language=language,
                        warmup=warmup,
                        device=device_target,
                        vad_filter=vad_filter,
                        model_dir=model_dir,
                        offline_mode=offline_mode,
                        progress_callback=progress_callback,
                        cancel_check=cancel_check,
                    )
                elif runtime in {"onnxruntime-genai", "onnx-asr", "granite-ctc"}:
                    case = _run_onnx_case(
                        audio_path=path,
                        model_name=model_name,
                        runs=runs,
                        language=language,
                        warmup=warmup,
                        device=device_target,
                        vad_filter=vad_filter,
                        model_dir=model_dir,
                        offline_mode=offline_mode,
                        progress_callback=progress_callback,
                        cancel_check=cancel_check,
                    )
                else:
                    raise ValueError(
                        f"Benchmark runtime for '{model_name}' is unknown. "
                        "Restart the app after updating, then refresh the local "
                        "model inventory."
                    )
            except BenchmarkCancelled:
                raise
            except TranscriptionCanceled as exc:
                # A transcriber's own model download hit the cancelled
                # download slot (an explicit cancel, or shutdown). That ends
                # the run; recording it as a failed case would leave a
                # permanent "error" row for something the user stopped.
                raise BenchmarkCancelled(str(exc) or "Benchmark canceled.") from exc
            except Exception as exc:
                case = BenchmarkCase(
                    model=model_name,
                    device="",
                    compute_type="",
                    download_seconds=0.0,
                    load_seconds=math.nan,
                    runs=[],
                    error=exception_reason(exc),
                )
            # Stamped here, so every runtime and every error case carries
            # the request it answered. The clock only for a finished case: a
            # failure's few seconds of loading say nothing about the run.
            clock = clock_monitor.end()
            case.cpu_clock = clock if case.error is None else CpuClockReading()
            case.requested_device = device_target
            case.requested_compute_type = display_compute_type
            cases.append(case)
            if case_callback is not None:
                case_callback(case)
    finally:
        clock_monitor.close()
    return cases


def _successful_cases(cases: list[BenchmarkCase]) -> list[BenchmarkCase]:
    return [case for case in cases if case.error is None and case.runs]


def _format_detail_value(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, tuple)):
        return ", ".join(_format_detail_value(item) for item in value)
    if value is None or value == "":
        return "-"
    return str(value)


def format_benchmark_summary(
    cases: list[BenchmarkCase],
    details: dict[str, Any] | None = None,
    environment: BenchmarkEnvironment | None = None,
) -> str:
    if not cases:
        lines = ["No benchmark results available."]
        if details:
            lines.extend(["", "Benchmark details:"])
            lines.extend(
                f"- {key}: {_format_detail_value(value)}"
                for key, value in details.items()
            )
        if environment is not None:
            lines.extend(["", "System details:"])
            lines.extend(
                f"- {key}: {_format_detail_value(value)}"
                for key, value in environment.summary_details().items()
                if _format_detail_value(value) != "-"
            )
        return "\n".join(lines)

    run_clock = benchmark_run_cpu_clock(cases)
    lines = ["Benchmark summary:", ""]
    if details:
        lines.extend(["Benchmark details:"])
        lines.extend(
            f"- {key}: {_format_detail_value(value)}" for key, value in details.items()
        )
        lines.append("")
    if environment is not None:
        lines.extend(["System details:"])
        lines.extend(
            f"- {key}: {_format_detail_value(value)}"
            for key, value in environment.summary_details(run_clock).items()
            if _format_detail_value(value) != "-"
        )
        lines.append("")

    for case in cases:
        status = "ok" if case.error is None else f"error: {case.error}"
        note = benchmark_request_note(case)
        if note:
            status = f"{status}; {note}"
        if case.runtime_details:
            status = f"{status}; runtime: {case.runtime_details}"
        if case.error is not None and not case.runs:
            device, compute_type = benchmark_export_request(case)
            runtime = f"requested {device}/{compute_type}"
        else:
            compute_type = benchmark_compute_type_label(
                case.requested_compute_type, case.compute_type
            )
            runtime = f"{case.device}/{compute_type}"
        lines.append(
            f"- {case.model} ({runtime}): "
            f"load={_format_seconds(case.load_seconds)}, "
            f"avg={_format_seconds(case.avg_seconds)}, "
            f"rtf={_format_number(case.avg_rtf)} [{status}]"
        )
        # With more than one run, also list each run so outliers/variance are
        # visible instead of only the average.
        if len(case.runs) > 1:
            for run in case.runs:
                lines.append(
                    f"    run {run.run_index}: "
                    f"{_format_seconds(run.seconds)}, "
                    f"rtf={_format_number(run.real_time_factor)}"
                )

    successful = _successful_cases(cases)
    fastest = _best_case(successful, lambda case: case.avg_seconds)
    best_rtf = _best_case(successful, lambda case: case.avg_rtf)
    if fastest is not None or best_rtf is not None:
        lines.append("")
    if fastest is not None:
        lines.append(
            "Fastest average latency: "
            f"{fastest.model} on {fastest.device} "
            f"({_format_seconds(fastest.avg_seconds)})"
        )
    if best_rtf is not None:
        lines.extend(
            [
                (
                    "Best real-time factor: "
                    f"{best_rtf.model} on {best_rtf.device} "
                    f"({_format_number(best_rtf.avg_rtf)})"
                ),
                "RTF < 1.0 means faster than real-time.",
            ]
        )
    return "\n".join(lines)


def _best_case(
    cases: list[BenchmarkCase], key: Callable[[BenchmarkCase], float]
) -> BenchmarkCase | None:
    """The case with the smallest measured `key`, or None when none has one.

    `min` over a NaN depends on the order the cases come in -- NaN compares
    False both ways, so the first case wins whatever its number -- and a
    stored run whose numbers were null has NaN there.
    """
    measured = [case for case in cases if math.isfinite(key(case))]
    if not measured:
        return None
    return min(measured, key=key)


def _write_csv(
    path: Path,
    cases: list[BenchmarkCase],
    environment: BenchmarkEnvironment | None = None,
) -> None:
    """Build the whole file, then replace the destination in one step.

    The path comes from `--csv-out`, so it is routinely a file that already
    exists. Writing into it directly truncates it before the first row is
    produced: measured on a transcript carrying one lone surrogate, an 880-byte
    file of the user's became a 422-byte fragment, because `UnicodeEncodeError`
    landed part-way through. That is the same defect the three settings-dialog
    exporters already fixed; this writer was the last one left, and it also
    skipped their `export_safe_text` pass, so a control byte a benchmarked
    model emits was written raw into the CSV here and replaced with U+FFFD
    there -- the same run, two different files.
    """
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(
        buffer,
        fieldnames=[
            "environment_os",
            "environment_python",
            "environment_cpu",
            "environment_logical_cpus",
            "environment_physical_cores",
            "environment_cpu_clock",
            "environment_cpu_cache",
            "environment_memory",
            "environment_memory_modules",
            "environment_gpus",
            "environment_frameworks",
            "environment_node",
            "row_type",
            "model",
            "device",
            "compute_type",
            "run_index",
            "seconds",
            "audio_duration_seconds",
            "real_time_factor",
            "transcript_chars",
            "transcript_words",
            "transcript",
            "detected_language",
            "language_probability",
            "download_seconds",
            "load_seconds",
            "avg_seconds",
            "stdev_seconds",
            "avg_rtf",
            "status",
            "runtime_details",
            "error",
            *BENCHMARK_APPENDED_EXPORT_HEADERS,
        ],
    )
    writer.writeheader()

    environment_row = _environment_csv_values(environment)
    for case in cases:
        status = "ok" if case.error is None else "error"
        device, compute_type = benchmark_export_request(case)
        case_values = {
            "device": device,
            "compute_type": compute_type,
            **dict(
                zip(
                    BENCHMARK_APPENDED_EXPORT_HEADERS,
                    benchmark_appended_export_values(case, environment),
                    strict=True,
                )
            ),
        }
        for run in case.runs:
            writer.writerow(
                spreadsheet_safe_mapping(
                    {
                        **environment_row,
                        **case_values,
                        "row_type": "run",
                        "model": case.model,
                        "run_index": run.run_index,
                        "seconds": run.seconds,
                        "audio_duration_seconds": run.audio_duration_seconds,
                        "real_time_factor": run.real_time_factor,
                        "transcript_chars": run.transcript_chars,
                        "transcript_words": run.transcript_words,
                        "transcript": run.transcript,
                        "detected_language": run.detected_language,
                        "language_probability": run.language_probability,
                        "download_seconds": case.download_seconds,
                        "load_seconds": case.load_seconds,
                        "avg_seconds": case.avg_seconds,
                        "stdev_seconds": case.stdev_seconds,
                        "avg_rtf": case.avg_rtf,
                        "status": status,
                        "runtime_details": case.runtime_details,
                        "error": case.error or "",
                    }
                )
            )

        writer.writerow(
            spreadsheet_safe_mapping(
                {
                    **environment_row,
                    **case_values,
                    "row_type": "summary",
                    "model": case.model,
                    "run_index": "",
                    "seconds": "",
                    "audio_duration_seconds": "",
                    "real_time_factor": "",
                    "transcript_chars": "",
                    "transcript_words": "",
                    "transcript": "",
                    "detected_language": (
                        case.runs[0].detected_language if case.runs else ""
                    ),
                    "language_probability": (
                        case.runs[0].language_probability if case.runs else ""
                    ),
                    "download_seconds": case.download_seconds,
                    "load_seconds": case.load_seconds,
                    "avg_seconds": case.avg_seconds,
                    "stdev_seconds": case.stdev_seconds,
                    "avg_rtf": case.avg_rtf,
                    "status": status,
                    "runtime_details": case.runtime_details,
                    "error": case.error or "",
                }
            )
        )

    atomic_write_bytes(path, export_safe_text(buffer.getvalue()).encode("utf-8"))


def _environment_csv_values(
    environment: BenchmarkEnvironment | None,
) -> dict[str, Any]:
    if environment is None:
        return {
            "environment_os": "",
            "environment_python": "",
            "environment_cpu": "",
            "environment_logical_cpus": "",
            "environment_physical_cores": "",
            "environment_cpu_clock": "",
            "environment_cpu_cache": "",
            "environment_memory": "",
            "environment_memory_modules": "",
            "environment_gpus": "",
            "environment_frameworks": "",
            "environment_node": "",
        }
    frameworks = [
        f"{name} {version}" for name, version in environment.frameworks.items()
    ]
    return {
        "environment_os": environment.os,
        "environment_python": environment.python,
        "environment_cpu": environment.cpu,
        # An unknown count leaves the cell empty rather than writing a bare 0,
        # which a reader would take for a measured value. `logical_cpus` is
        # `os.cpu_count() or 0`, so its 0 is the same unknown.
        "environment_logical_cpus": environment.logical_cpus or "",
        "environment_physical_cores": environment.physical_cores or "",
        "environment_cpu_clock": environment.cpu_clock,
        "environment_cpu_cache": environment.cpu_cache,
        "environment_memory": environment.memory,
        "environment_memory_modules": environment.memory_modules,
        "environment_gpus": ", ".join(environment.gpus),
        "environment_frameworks": ", ".join(frameworks),
        "environment_node": environment.node,
    }


__all__ = [
    "BENCHMARK_APPENDED_EXPORT_HEADERS",
    "BenchmarkCancelled",
    "BenchmarkCase",
    "BenchmarkRun",
    "PlannedBenchmarkCase",
    "_case_from_dict",
    "_format_number",
    "_format_seconds",
    "_run_case",
    "_safe_float",
    "_successful_cases",
    "_write_csv",
    "benchmark_appended_export_values",
    "benchmark_compute_type_label",
    "benchmark_export_request",
    "benchmark_request_note",
    "benchmark_run_cpu_clock",
    "format_benchmark_summary",
    "normalize_webgpu_benchmark_devices",
    "planned_benchmark_cases",
    "run_benchmark_cases",
]
