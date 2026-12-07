from __future__ import annotations

import fnmatch
import logging
import os
import queue
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from .. import local_runtime_support, silero_vad
from ..config import (
    AUDIO_SAMPLE_RATE,
    DEFAULT_CUSTOM_VOCABULARY,
    DEFAULT_FASTER_WHISPER_MODEL_SIZE,
    DEFAULT_LANGUAGE_MODE,
    DEFAULT_SILENCE_GATE_ENABLED,
    DEFAULT_SILENCE_GATE_THRESHOLD,
    DOC_MODELS_PATH,
    DOC_SSL_PROXY_PATH,
    FASTER_WHISPER_MODEL_SIZES,
    LOCAL_ONNX_MODEL_SIZES,
    MODEL_REPO_MAP,
    MODELS_WITHOUT_MODELSCOPE_MIRROR,
    RETIRED_LOCAL_MODEL_REPOS,
    SILERO_STREAM_MIN_PROBABILITY,
    STREAMING_ABORT_JOIN_TIMEOUT_S,
    STREAMING_NEW_SEGMENT_MIN_SPEECH_S,
    STREAMING_PARTIAL_INTERVAL_S,
    STREAMING_PARTIAL_MIN_AUDIO_S,
    STREAMING_PARTIAL_WINDOW_S,
    STREAMING_SPEECH_RUN_WINDOW_MS,
    VALID_MODEL_SIZES,
    language_modes_for_selection,
    parse_custom_vocabulary,
)
from ..model_download_coordinator import cache_directory_key
from ..model_download_progress import (
    ProgressHook,
    completed_download_bytes,
    hub_progress_tqdm_class,
    offset_progress_hook,
    report_unknown_download_progress,
)
from ..ssl_utils import is_ssl_error as _is_ssl_error
from ..streaming_text import merge_rolling_window, merge_rolling_window_transcript
from ..vad import measure_longest_speech_run_s, measure_peak_windowed_rms_pcm
from ._pcm_audio import pcm16_wav_bytes
from .base import (
    AudioInput,
    ITranscriber,
    ModelNotCachedError,
    StreamCancellation,
    StreamingCallback,
    StreamingErrorCallback,
    TranscriptionCanceled,
    TranscriptionError,
    canceled_download_is_a_cancel,
)
from .local_webgpu_asr import default_hf_cache_dir

logger = logging.getLogger(__name__)

# How long a stream may run without a single quiet slice before the log
# says the noise floor has disabled pause detection.
_NOISE_FLOOR_WARN_AFTER_S = 20.0

_STREAM_SENTINEL = object()
_DOWNLOAD_ALLOW_PATTERNS: list[str] = [
    "config.json",
    "preprocessor_config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.*",
]

# --- HuggingFace repo mapping (imported from config) ---
_MODEL_REPO_MAP = MODEL_REPO_MAP


@dataclass
class _StreamResult:
    error: Exception | None = None
    final_text: str = ""
    merged_text: str = ""
    last_partial_at: float = 0.0
    last_partial_size: int = 0
    error_reported: bool = False
    # Audio skipped as silence since the last decoded window. Once it exceeds
    # the window length the next window can no longer overlap what was already
    # transcribed, so it is a new segment and must be appended, not merged.
    silent_seconds: float = 0.0
    # Text closed off by an earlier measured pause. A later unalignable
    # window replaces only what follows it, so one bad window costs one
    # segment instead of the whole dictation.
    segment_floor: str = ""
    loud_since: float | None = None
    noise_floor_warned: bool = False
    # Once per session, like `noise_floor_warned`: the partial callback runs
    # every ~350 ms, so an unbounded log would flood.
    partial_callback_failed: bool = False
    # The byte range of the audio the last decode covered. When the next
    # window starts at or after `last_window_end` the two share no audio at
    # all -- see `_window_shares_no_audio_with_the_last`.
    last_window_start: int = 0
    last_window_end: int = 0
    slow_decode_warned: bool = False


@dataclass(frozen=True)
class _StreamingSession:
    """State owned by exactly one streaming worker.

    A timed-out abort may leave its daemon worker alive briefly. Keeping every
    mutable input and output on this generation-scoped object prevents that
    retired worker from reading audio or publishing results into a later
    session.
    """

    generation: int
    audio_queue: queue.Queue[bytes | object]
    on_partial: StreamingCallback | None
    on_error: StreamingErrorCallback | None
    pcm_buffer: bytearray = field(default_factory=bytearray)
    done: Future[None] = field(default_factory=Future)
    result: _StreamResult = field(default_factory=_StreamResult)
    cancellation: StreamCancellation = field(default_factory=StreamCancellation)


def _model_cache_dirs(model_name: str, model_dir: str = "") -> list[Path]:
    """Return possible cache directories for a model.

    Includes both HuggingFace-style cache folders and flat model folders.
    """
    # A retired model has no download any more but still has a folder the
    # Models tab can list and delete, found by the same exact names.
    repo_id = _MODEL_REPO_MAP.get(model_name) or RETIRED_LOCAL_MODEL_REPOS.get(
        model_name
    )
    if repo_id is None:
        return []

    search_dirs: list[str] = []
    if model_dir and model_dir.strip():
        search_dirs.append(model_dir.strip())
    search_dirs.append(default_hf_cache_dir())

    folder_name = f"models--{repo_id.replace('/', '--')}"
    repo_basename = repo_id.rsplit("/", 1)[-1]

    seen: set[Path] = set()
    dirs: list[Path] = []
    for base_dir in search_dirs:
        # `Path` equality does not fold `..`, so a Model Dir spelled through
        # the default cache with one listed the same directory twice, and a
        # held partial in it was counted as two files left. Nor does it fold
        # an 8.3 short name onto the long spelling (`AVERYL~1` beside
        # `a very long name`): the property wanted is "the same directory
        # on disk", which `realpath` answers for a directory that exists and
        # leaves a missing one as spelled. The returned paths keep the
        # spelling the user gave apart from what `normpath` folds (a trailing
        # separator, forward slashes, `..`); an 8.3 name and a `\\?\` prefix
        # survive in them, while the key folds the prefix away.
        base = Path(os.path.normpath(base_dir))
        key = cache_directory_key(base)
        if key in seen:
            continue
        seen.add(key)
        dirs.extend((base / folder_name, base / repo_basename))
    return dirs


def download_destination_dir(model_name: str, model_dir: str = "") -> Path | None:
    """Return the one directory a download for this model writes into.

    Download progress is derived from cache growth, so it must watch exactly the
    directory the downloader targets — never merely a *candidate* location for an
    existing copy. Local ONNX models download into a flat `local_dir`;
    faster-whisper models download into the HuggingFace blob/snapshot cache under
    the configured `cache_dir`. Measuring any other layout or cache root reports a
    foreign directory's size as this download's progress, which is how a stale
    full-repo copy could show 100% while the real download had barely started.
    """
    if model_name in LOCAL_ONNX_MODEL_SIZES:
        from .local_webgpu_asr import webgpu_download_destination

        return webgpu_download_destination(model_name, model_dir)

    repo_id = _MODEL_REPO_MAP.get(model_name)
    if repo_id is None:
        return None

    base_dir = (
        model_dir.strip() if model_dir and model_dir.strip() else default_hf_cache_dir()
    )
    return Path(base_dir) / f"models--{repo_id.replace('/', '--')}"


def estimate_cached_model_bytes(model_name: str, model_dir: str = "") -> int:
    """Estimate the current on-disk bytes of a model's download destination.

    Until that destination exists, fall back to a cache root holding a
    *complete, loadable* snapshot. A local ONNX model cached in the legacy
    `models--<repo>` layout is still resolved and loaded from there, so
    measuring only the flat destination reported 0 bytes and a 0% "Downloading"
    bar for a model that is fully present.

    The fallback deliberately requires a valid snapshot rather than taking the
    largest candidate directory. Sizing any candidate is what let the NAR
    repo's 9.4 GB fp32 conversion copy pose as this model's download progress;
    it carries none of the required `int8/*` files, so it can never qualify.
    An in-flight download has no valid snapshot anywhere either, so it starts
    at 0% and is measured only at its destination.

    It is also ONNX-only, for the reason the first paragraph gives: those
    models really are loaded from the other root. A faster-whisper model is
    not -- `WhisperModel(download_root=...)` reads one cache root -- so a copy
    in the default cache while a Model Dir is configured is a *different*
    file set, and sizing it reported a download that had not started as
    complete. Measured before this: 7 of 78 MB from a synthetic copy, i.e.
    100% for a real one, on the first tick.
    """
    root = download_destination_dir(model_name, model_dir)
    if root is not None and root.is_dir():
        return _directory_size_bytes(root)
    cached_root = _complete_cached_model_root(model_name, model_dir)
    return 0 if cached_root is None else _directory_size_bytes(cached_root)


def _complete_cached_model_root(model_name: str, model_dir: str = "") -> Path | None:
    if model_name not in LOCAL_ONNX_MODEL_SIZES:
        # Faster-whisper has no second root to fall back to: the loader reads
        # exactly `download_destination_dir`, which the caller already sized.
        return None
    from .local_webgpu_asr import resolve_cached_webgpu_model_root

    return resolve_cached_webgpu_model_root(model_name, model_dir)


def _directory_size_bytes(root: Path) -> int:
    if not root.is_dir():
        return 0
    total = 0
    try:
        for path in root.rglob("*"):
            # A HuggingFace snapshot entry can be a symlink to a blob that is
            # already counted; stat() follows it, so counting both doubles the
            # measured size and reports 100% at half a download.
            if path.is_symlink() or not path.is_file():
                continue
            try:
                total += path.stat().st_size
            except OSError:
                continue
    except OSError:
        return total
    return total


def cached_model_paths(model_name: str, model_dir: str = "") -> list[Path]:
    """Return existing local directories that contain the model cache."""
    return [
        candidate
        for candidate in _model_cache_dirs(model_name, model_dir)
        if candidate.exists()
    ]


def delete_cached_model(
    model_name: str,
    model_dir: str = "",
    *,
    confirmed_paths: tuple[Path, ...] | None = None,
) -> int:
    """Delete local cache directories for a model.

    Returns the number of removed directories.
    """
    removed = 0
    roots = (
        cached_model_paths(model_name, model_dir)
        if confirmed_paths is None
        else confirmed_paths
    )
    for root in roots:
        try:
            shutil.rmtree(root)
            removed += 1
        except FileNotFoundError:
            continue
    return removed


class IncompleteCleanup(NamedTuple):
    """What `cleanup_incomplete_model_download` removed, and what it could not.

    Counted after a successful `unlink`, not around it: the size used to be
    added before the call and the file after, so a partial another program
    still held -- the killed download child wedged in a kernel read, a virus
    scanner -- reported its bytes as removed and itself as gone ("Removed 1
    incomplete file (0.5 MB)" for 1,000 bytes removed and 500,000 left, and
    "No incomplete files remained." with the file on the disk). `left_files`
    is what lets the callers say the file is still there.
    """

    removed_files: int = 0
    removed_bytes: int = 0
    left_files: int = 0


_PARTIAL_REMOVED = "removed"
_PARTIAL_GONE = "gone"
_PARTIAL_LEFT = "left"
# huggingface_hub's own suffix, and the ModelScope mirror's. Only the first is
# swept on the way into a download: the mirror does resume its `*.ms-part`
# files, so deleting one throws away bytes it would not fetch again.
_HUB_PARTIAL_PATTERNS = ("*.incomplete",)
_ALL_PARTIAL_PATTERNS = ("*.incomplete", "*.ms-part")
# Long enough for a delete another program has under way to finish; a held
# file is refused again after it either way.
_PARTIAL_RETRY_DELAY_S = 0.01


def _clear_read_only(path: Path) -> int | None:
    """Give a read-only file its write bit back, best-effort.

    Returns the mode to restore if the attribute was cleared, else None.
    """
    try:
        mode = path.stat().st_mode
    except OSError:
        return None
    if mode & stat.S_IWRITE:
        return None
    try:
        path.chmod(mode | stat.S_IWRITE)
    except OSError:
        return None
    return mode


def _unlink_once(path: Path) -> str | None:
    """First unlink attempt: removed, gone, or None when it was refused."""
    try:
        path.unlink()
        return _PARTIAL_REMOVED
    except FileNotFoundError:
        return _PARTIAL_GONE
    except OSError:
        return None


def _retry_unlink(path: Path, original_mode: int | None) -> str:
    """Second attempt at a refused partial: removed, gone, or left.

    A refused unlink means "held by another program" only while the file
    stays on the disk. Windows refuses the unlink with ERROR_ACCESS_DENIED
    while another program is deleting the same file -- a scanner
    quarantining it, the killed download child tearing down -- and the file
    is gone a moment later; counted as left, that was 343 files "could not
    be removed: still in use" on an empty disk (measured with a racing
    deleter), and `exists()` alone still answered True for a few of them
    inside that moment. A retry after a pause tells the cases apart: a held
    file is refused again, a file being deleted is not found, and a lock
    that was only transient lets the retry remove it. A read-only partial
    is refused for good and is not "in use": a backup tool restored it, or
    a copy carried the attribute over. It is as unusable as any other
    partial -- the mirror's resume could not append to a read-only file, and
    huggingface_hub reads none of its own back -- so the caller cleared the
    attribute before the pause (measured: reported as "still in use" on
    every cleanup with nothing holding it), and a file that stays gets it
    back (`original_mode`), so the cleanup leaves it as it found it.
    """
    try:
        path.unlink()
        return _PARTIAL_REMOVED
    except FileNotFoundError:
        return _PARTIAL_GONE
    except OSError:
        if not path.exists():
            return _PARTIAL_GONE
    if original_mode is not None:
        try:
            path.chmod(original_mode)
        except OSError:
            pass
    return _PARTIAL_LEFT


def _partials_below(root: Path, patterns: tuple[str, ...]) -> list[Path]:
    """Files matching `patterns` below `root`, never through a link.

    `Path.rglob` walks through an NTFS junction, so a user who relocated
    `blobs/` with one had partials removed in the folder it points to -- a
    place this cleanup was never asked about (review round 3, 2026-09-21).
    The walk prunes junctions and symbolic links before descending; a
    directory it cannot list is skipped rather than aborting the sweep.
    """
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [
            name
            for name in dirnames
            if not os.path.isjunction(os.path.join(dirpath, name))
            and not os.path.islink(os.path.join(dirpath, name))
        ]
        found.extend(
            Path(dirpath, name)
            for name in filenames
            if any(fnmatch.fnmatch(name, pattern) for pattern in patterns)
        )
    return found


def _remove_partials_under(root: Path, patterns: tuple[str, ...]) -> IncompleteCleanup:
    """Remove every partial matching `patterns` below one directory.

    Shared by the user-driven cleanup, which sweeps every candidate cache root
    for both suffixes, and by `remove_orphaned_hub_partials`, which clears
    huggingface_hub's own suffix out of the one directory a download is about
    to write into. Neither prunes directories here.
    """
    removed_files = 0
    removed_bytes = 0
    left_files = 0
    if not root.is_dir():
        return IncompleteCleanup()
    # Every file gets its first attempt before the one pause, so the pause is
    # paid once per sweep and not once per refused file (50 held partials took
    # 0.53 s with a pause each).
    refused: list[tuple[Path, int, int | None]] = []
    for path in _partials_below(root, patterns):
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        outcome = _unlink_once(path)
        if outcome is None:
            refused.append((path, size, _clear_read_only(path)))
        elif outcome == _PARTIAL_REMOVED:
            removed_files += 1
            removed_bytes += size
    if refused:
        time.sleep(_PARTIAL_RETRY_DELAY_S)
        for path, size, original_mode in refused:
            outcome = _retry_unlink(path, original_mode)
            if outcome == _PARTIAL_REMOVED:
                removed_files += 1
                removed_bytes += size
            elif outcome == _PARTIAL_LEFT:
                left_files += 1
    return IncompleteCleanup(removed_files, removed_bytes, left_files)


def cleanup_incomplete_model_download(
    model_name: str,
    model_dir: str = "",
    *,
    destination_only: bool = False,
) -> IncompleteCleanup:
    """Remove unusable partial files left by an interrupted model download."""
    if destination_only:
        root = download_destination_dir(model_name, model_dir)
        if root is None or root.is_symlink() or os.path.isjunction(root):
            return IncompleteCleanup()
        return _remove_partials_under(root, _ALL_PARTIAL_PATTERNS)

    removed_files = 0
    removed_bytes = 0
    left_files = 0
    for root in _model_cache_dirs(model_name, model_dir):
        if not root.is_dir():
            continue
        cleanup = _remove_partials_under(root, _ALL_PARTIAL_PATTERNS)
        removed_files += cleanup.removed_files
        removed_bytes += cleanup.removed_bytes
        left_files += cleanup.left_files

        try:
            directories = sorted(
                (path for path in root.rglob("*") if path.is_dir()),
                key=lambda path: len(path.parts),
                reverse=True,
            )
        except OSError:
            directories = []
        for directory in [*directories, root]:
            try:
                directory.rmdir()
            except OSError:
                continue
    return IncompleteCleanup(removed_files, removed_bytes, left_files)


def remove_orphaned_hub_partials(
    model_name: str,
    model_dir: str = "",
) -> IncompleteCleanup:
    """Clear `*.incomplete` out of the directory a download is about to write.

    huggingface_hub 1.32.0 downloads each file to a process-unique
    `<etag>.<8 hex>.incomplete` and deletes it in a `finally` because "it
    could not be reused anyway" (`file_download.py`,
    `_download_to_tmp_and_move`, upstream PR #4228). The app cancels a
    download by killing the child, so that `finally` never runs: the partial
    stays on the disk and no later download ever reads it -- 1.8.0 resumed
    `<etag>.incomplete`, this version does not. Measured against a local Hub
    stand-in: after a kill at 33.7 MB the next run requested the file with no
    `Range` header, while the parent's first directory sample still read
    34 MB. The high-water mark is kept on purpose, so the line stood at "34 of
    78 MB (approx. 43%), measuring speed" for four seconds until the restarted
    transfer caught up with it; for a 1.5 GB model killed at 80% that is
    minutes of a frozen percentage, which is the symptom this whole rework was
    for. Nothing else removed the file either, short of the user pressing
    Cancel on that model later.

    Narrow on purpose. Only `*.incomplete`: the ModelScope mirror does resume
    its `*.ms-part` files. Only `download_destination_dir`, never the
    candidate roots of `_model_cache_dirs`: another root may hold a partial of
    a download this one does not touch. No directory pruning: the download is
    about to need those directories.

    Never raises, and never counts what it did not do. A partial that cannot
    be removed -- a foreign tool really is fetching the same model into the
    same directory -- is left and counted, and the download starts anyway.
    """
    try:
        destination = download_destination_dir(model_name, model_dir)
        cleanup = (
            IncompleteCleanup()
            if destination is None
            else _remove_partials_under(destination, _HUB_PARTIAL_PATTERNS)
        )
    except Exception:
        # Housekeeping on the way in. A download that cannot start because a
        # directory could not be listed would be worse than the orphan.
        logger.warning(
            "model_download_orphaned_partials_failed model=%s",
            model_name,
            exc_info=True,
        )
        return IncompleteCleanup()
    if cleanup.removed_files or cleanup.left_files:
        logger.info(
            "model_download_orphaned_partials model=%s removed=%s bytes=%s left=%s",
            model_name,
            cleanup.removed_files,
            cleanup.removed_bytes,
            cleanup.left_files,
        )
    return cleanup


def _settle_symlink_probe(destination: Path | None) -> None:
    """Run huggingface_hub's symlink test once before the download threads do.

    `are_symlinks_supported` writes `True` into its per-directory cache
    *before* it runs its test (`file_download.py`, the
    `_are_symlinks_supported_in_dir` assignment). On Windows without the
    symlink privilege -- this machine, and every user who has not turned on
    Developer Mode -- a second download thread that asks inside that window
    reads the `True`, calls `os.symlink` and dies with `OSError [WinError
    1314]`, which is not the `PermissionError` `_create_symlink` catches. The
    whole `snapshot_download` then fails, and the app falls back to the
    ModelScope mirror or, for a model without one, reports a failed download.
    Measured against a zero-latency local Hub stand-in, three small files and
    a fresh cache per run: 11 of 12 runs failed cold, 0 of 12 after one serial
    call here. With real network latency the rate is lower and unknown.

    The key is the storage folder, because that is the `commonpath` of a blob
    and its snapshot pointer, which is what `_create_symlink` asks with. Only
    this layout is affected: a flat `local_dir` download creates no symlinks.
    """
    if destination is None:
        return
    try:
        from huggingface_hub.file_download import (  # type: ignore
            are_symlinks_supported,
        )

        are_symlinks_supported(destination)
    except Exception:
        # An upstream rename costs the mitigation, not the download. One line
        # per download start, which is rare enough to read as a diagnosis.
        logger.warning("hub_symlink_probe_unavailable", exc_info=True)


def format_model_download_error(model_name: str, exc: Exception) -> str:
    ssl_hint = (
        " The failure looked like a certificate error, which a corporate proxy "
        "also produces; if the network does allow Hugging Face, point "
        f"REQUESTS_CA_BUNDLE at your CA bundle and retry. See {DOC_SSL_PROXY_PATH}."
        if _is_ssl_error(exc)
        else ""
    )
    if model_name in MODELS_WITHOUT_MODELSCOPE_MIRROR:
        # The generic wording ends in "check your internet connection", which
        # sends people chasing the one thing that is fine. This model simply
        # has no second source. A TLS-intercepting proxy reports the block as a
        # certificate failure, so both causes are named rather than guessed at.
        return (
            f"'{model_name}' could not be downloaded: Hugging Face is not "
            "reachable from this machine and this model has no ModelScope "
            "mirror, so there is no second source to fall back to. Download it "
            "on an unrestricted machine and point 'Model Dir' at it, pick a "
            "mirrored model, or ask IT to allow huggingface.co. See "
            f"{DOC_MODELS_PATH}.{ssl_hint}"
        )
    if _is_ssl_error(exc):
        return (
            "SSL certificate verification failed while downloading the model. "
            "This is commonly caused by a corporate proxy. "
            "Set REQUESTS_CA_BUNDLE to your corporate CA bundle or download the model "
            f"on another machine. See {DOC_SSL_PROXY_PATH} and {DOC_MODELS_PATH}."
        )
    return f"Model download failed for '{model_name}': {exc}"


def download_model_snapshot(
    model_name: str,
    model_dir: str = "",
    *,
    progress_hook: ProgressHook | None = None,
) -> str:
    """Fetch one model, optionally reporting its byte counts.

    `progress_hook` is how the download worker turns huggingface_hub's own
    accounting into the percentage the UI shows; see
    `model_download_progress.hub_progress_tqdm_class`. Without one nothing is
    measured and no bar is installed, which is the call `scripts/download_model.py`
    makes. The transcribers' own load-path downloads run in the worker process
    (`local_model_download.download_model_via_worker_process`), which passes a
    hook but does not display it.

    The two pieces of housekeeping below run either way, because both are
    about the download itself rather than about reporting it.
    """
    if model_name in LOCAL_ONNX_MODEL_SIZES:
        from .local_webgpu_asr import download_webgpu_model_snapshot

        return download_webgpu_model_snapshot(
            model_name, model_dir, progress_hook=progress_hook
        )

    try:
        from huggingface_hub import snapshot_download  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "huggingface_hub is not installed. Install dependencies and try again."
        ) from exc

    repo_id = _MODEL_REPO_MAP.get(model_name)
    if repo_id is None:
        raise ValueError(f"Unknown model '{model_name}'.")

    destination = download_destination_dir(model_name, model_dir)
    # Both before the first byte is asked for: a partial of a killed download
    # is never read back and only holds the percentage where it left off, and
    # hub's symlink probe kills whichever download thread loses the race with
    # it. See `remove_orphaned_hub_partials` and `_settle_symlink_probe`.
    remove_orphaned_hub_partials(model_name, model_dir)
    _settle_symlink_probe(destination)

    kwargs: dict[str, object] = {
        "allow_patterns": _DOWNLOAD_ALLOW_PATTERNS,
    }
    if model_dir and model_dir.strip():
        kwargs["cache_dir"] = model_dir.strip()
    if progress_hook is not None:
        # Files already complete never reach the hook: huggingface_hub returns
        # them before it builds a bar. See `completed_download_bytes`. Both
        # the scan and the bar stay behind this check, so a call with no hook
        # reads nothing off the disk and installs nothing into the download.
        kwargs["tqdm_class"] = hub_progress_tqdm_class(
            offset_progress_hook(
                progress_hook,
                completed_download_bytes(model_name, destination),
            )
        )

    try:
        return str(snapshot_download(repo_id, **kwargs))
    except Exception as exc:
        return _download_faster_whisper_via_modelscope(
            repo_id, model_dir, model_name, exc, progress_hook=progress_hook
        )


def _download_faster_whisper_via_modelscope(
    repo_id: str,
    model_dir: str,
    model_name: str,
    hf_error: Exception,
    *,
    progress_hook: ProgressHook | None = None,
) -> str:
    """Fall back to the ModelScope mirror when Hugging Face is unreachable.

    Corporate proxies (e.g. Zscaler) may block Hugging Face wholesale. ModelScope
    hosts the same repo IDs and serves the weights from its own CDN. The files
    are written into the standard Hugging Face hub cache layout so faster-whisper
    resolves them exactly like a real download.
    """
    from . import modelscope_mirror as ms

    if not ms.modelscope_fallback_enabled() or not ms.repo_available(repo_id):
        raise RuntimeError(
            format_model_download_error(model_name, hf_error)
        ) from hf_error

    cache_dir = (
        model_dir.strip() if model_dir and model_dir.strip() else default_hf_cache_dir()
    )
    logger.warning(
        "Hugging Face download failed for %s (%s); trying ModelScope mirror.",
        repo_id,
        hf_error,
    )
    # The mirror has no progress hook, so the last reported figure would have
    # stayed frozen on screen for the whole transfer. Retire it: the mirror
    # writes its files sequentially into the destination, which is exactly the
    # case directory growth measures correctly.
    report_unknown_download_progress(progress_hook)
    try:
        path = ms.download_faster_whisper_to_cache(
            repo_id, cache_dir, allow_patterns=_DOWNLOAD_ALLOW_PATTERNS
        )
    except Exception as ms_error:
        raise RuntimeError(
            f"Model download for '{model_name}' failed on Hugging Face "
            f"({hf_error}) and on the ModelScope mirror ({ms_error})."
        ) from ms_error
    logger.info("Downloaded %s from ModelScope mirror.", repo_id)
    return path


# What `WhisperModel` reads from a snapshot (faster_whisper/transcribe.py,
# 1.2.1). Without `tokenizer.json` it fetches openai/whisper-tiny's tokenizer
# from the Hub, without a `vocabulary.*` file CTranslate2 cannot load the
# model, and without `preprocessor_config.json` the feature extractor keeps
# its 80-mel default where large-v3 and its descendants expect 128. A snapshot
# holding only `config.json` and `model.bin` -- an interrupted download that
# finished the weights before a small file -- was counted as installed, and
# the constructor then fetched the rest itself, past the download slot, the
# orphan removal and the settled symlink probe (review round 3, 2026-09-21).
_SNAPSHOT_REQUIRED_FILES = frozenset({"config.json", "model.bin", "tokenizer.json"})
_SNAPSHOT_VOCABULARY_PREFIX = "vocabulary."
# The repositories that ship `preprocessor_config.json` (their Hugging Face
# file listings, read 2026-09-27). Since `small`, which shipped none, was
# retired (2026-12-07) every offered Whisper size is here; the set stays its
# own because a future size may not need the file.
# `scripts/import_model.py` validates an import against the same set.
PREPROCESSOR_CONFIG_MODELS = frozenset(
    {"large-v3", "large-v3-turbo", "distil-large-v3.5"}
)


def _snapshot_is_complete(directory: Path, model_name: str) -> bool:
    if not directory.is_dir():
        return False
    try:
        files = {entry.name for entry in directory.iterdir() if entry.is_file()}
    except OSError:
        return False
    required = set(_SNAPSHOT_REQUIRED_FILES)
    if model_name in PREPROCESSOR_CONFIG_MODELS:
        required.add("preprocessor_config.json")
    return required.issubset(files) and any(
        name.startswith(_SNAPSHOT_VOCABULARY_PREFIX) for name in files
    )


def _valid_model_snapshot(cache_dir: Path, model_name: str) -> Path | None:
    """Find a loadable local snapshot, preferring the one named by `refs/main`.

    An interrupted update can leave the ref pointing at an incomplete snapshot.
    A complete older one can still be loaded directly without network access.
    """
    snapshots_dir = cache_dir / "snapshots"
    ref = cache_dir / "refs" / "main"
    revision = ""
    try:
        if ref.is_file():
            with ref.open(encoding="utf-8") as handle:
                revision = handle.read(256).strip()
    except (OSError, UnicodeError):
        pass
    # A ref may only name a directory immediately inside snapshots.
    if (
        revision
        and revision not in {".", ".."}
        and not any(char in revision for char in ("/", "\\", ":", "\x00"))
    ):
        current = snapshots_dir / revision
        if _snapshot_is_complete(current, model_name):
            return current

    try:
        for snapshot in sorted(snapshots_dir.iterdir()):
            if _snapshot_is_complete(snapshot, model_name):
                return snapshot
    except OSError:
        pass
    return None


def _has_valid_model_snapshot(cache_dir: Path, model_name: str) -> bool:
    return _valid_model_snapshot(cache_dir, model_name) is not None


def resolve_cached_whisper_snapshot(
    model_name: str, model_dir: str = ""
) -> Path | None:
    destination = download_destination_dir(model_name, model_dir)
    if destination is None:
        return None
    return _valid_model_snapshot(destination, model_name)


def find_cached_models(model_dir: str = "") -> list[str]:
    """Scan HF cache (and optional custom model_dir) for cached models.

    Returns short model names (e.g. ``["large-v3", "parakeet-tdt-0.6b-v3"]``) in
    the canonical order of ``VALID_MODEL_SIZES``.

    The two families answer the question differently, because they *load*
    differently. The faster-whisper loader takes a complete snapshot from the
    `models--<repo>` layout under its one configured cache root, the default
    when Model Dir is empty. The inventory looks in the same directory.

    The ONNX models are delegated to `find_cached_webgpu_models`, which
    validates each model's own required file list and deliberately does accept
    the other roots and the legacy layout: `resolve_cached_webgpu_model_root`
    loads from them, so a copy there really does mean nothing is downloaded.
    """
    found: set[str] = set()

    for short_name in FASTER_WHISPER_MODEL_SIZES:
        destination = download_destination_dir(short_name, model_dir)
        if destination is not None and _has_valid_model_snapshot(
            destination, short_name
        ):
            found.add(short_name)

    try:
        from .local_webgpu_asr import find_cached_webgpu_models

        # `model_dir` unchanged rather than defaulted. Behaviour-neutral --
        # the ONNX scan adds the default cache itself -- but defaulting a root
        # before handing it to a function that defaults the same root reads as
        # if it mattered. NOT "like the Whisper loop above", which this comment
        # used to say and which stopped being true when that loop narrowed to
        # `download_destination_dir`: it now looks in exactly one directory,
        # and the docstring explains why the two families differ.
        found.update(find_cached_webgpu_models(model_dir))
    except Exception:
        pass

    # Return in the canonical order from VALID_MODEL_SIZES.
    return [m for m in VALID_MODEL_SIZES if m in found]


def find_retired_models_on_disk(model_dir: str = "") -> list[str]:
    """The retired models whose folder still exists, in the roster's order.

    Presence of the folder is the test, not a validated snapshot: the point is
    to offer the space back, and a half-removed copy holds space too. Never
    part of `find_cached_models`, which answers "can this be run".
    """
    return [
        name
        for name in RETIRED_LOCAL_MODEL_REPOS
        if cached_model_paths(name, model_dir)
    ]


def _default_model_factory(*args, **kwargs):
    from faster_whisper import WhisperModel  # type: ignore

    return WhisperModel(*args, **kwargs)


class LocalFasterWhisperTranscriber(ITranscriber):
    def __init__(
        self,
        model_size: str = DEFAULT_FASTER_WHISPER_MODEL_SIZE,
        language_mode: str = DEFAULT_LANGUAGE_MODE,
        device: str = "auto",
        compute_type: str = "int8",
        vad_filter: bool = True,
        stream_sample_rate: int = AUDIO_SAMPLE_RATE,
        stream_partial_interval_s: float = STREAMING_PARTIAL_INTERVAL_S,
        stream_partial_min_audio_s: float = STREAMING_PARTIAL_MIN_AUDIO_S,
        stream_partial_window_s: float = STREAMING_PARTIAL_WINDOW_S,
        stream_final_full_pass: bool = True,
        silence_gate_enabled: bool = DEFAULT_SILENCE_GATE_ENABLED,
        silence_gate_threshold: float = DEFAULT_SILENCE_GATE_THRESHOLD,
        model_factory=None,
        offline_mode: bool = False,
        model_dir: str = "",
        custom_vocabulary: str = DEFAULT_CUSTOM_VOCABULARY,
    ) -> None:
        self.model_size = model_size
        # Needs self.model_size, so this must run after it is assigned above.
        self.set_language_mode(language_mode)
        self.device = device
        self.compute_type = compute_type
        self.vad_filter = vad_filter
        self.stream_sample_rate = max(1, int(stream_sample_rate))
        self.stream_partial_interval_s = max(0.0, float(stream_partial_interval_s))
        self.stream_partial_min_audio_s = max(0.0, float(stream_partial_min_audio_s))
        self.stream_partial_window_s = max(0.0, float(stream_partial_window_s))
        self.stream_final_full_pass = bool(stream_final_full_pass)
        # Streaming windows use the same gate as batch: a window with no speech
        # in it must not be decoded, because the model invents words from it.
        self.silence_gate_enabled = bool(silence_gate_enabled)
        self.silence_gate_threshold = float(silence_gate_threshold)
        self._model_factory = model_factory or _default_model_factory
        self._model = None
        self._model_lock = threading.Lock()
        self._offline_mode = offline_mode
        self._model_dir = (model_dir or "").strip()
        self._initial_prompt = self._build_initial_prompt(custom_vocabulary)

        self._stream_lock = threading.Lock()
        self._stream_active = False
        self._stream_generation = 0
        self._stream_session: _StreamingSession | None = None
        self._stream_thread: threading.Thread | None = None
        # Kept as a test/debug convenience for inspecting a non-running buffer.
        # Live workers never read this alias; they receive their session object.
        self._stream_pcm_buffer = bytearray()

    def set_cancel_check(self, cancel_check: Callable[[], bool] | None) -> None:
        """Install a callable polled during batch decoding to stop early.

        faster-whisper decodes lazily per segment, so checking between segments
        lets a long batch transcription be aborted promptly without finishing
        the whole recording.
        """
        # Through the base class: it also re-arms the once-per-check log latch,
        # and this runtime is cached for the whole app lifetime, so skipping
        # that reduced "once per installed check" to once per process.
        super().set_cancel_check(cancel_check)

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        with self._model_lock:
            if self._model is None:
                # Before the download below, which would otherwise fetch
                # hundreds of megabytes for a model whose runtime cannot be
                # imported here. Only the real import is asked: a factory
                # handed in by a caller supplies its own runtime.
                default_factory = self._model_factory is _default_model_factory
                if default_factory:
                    reason = local_runtime_support.unavailable_reason(self.model_size)
                    if reason:
                        raise TranscriptionError(reason)
                kwargs: dict = {
                    "device": self.device,
                    "compute_type": self.compute_type,
                }
                snapshot = self._coordinated_download_if_missing()
                self._raise_if_canceled()
                if default_factory:
                    if snapshot is None:
                        if self._offline_mode:
                            raise ModelNotCachedError(
                                f"Whisper model '{self.model_size}' is not cached "
                                "locally. Disable Offline mode or download it "
                                f"first. See {DOC_MODELS_PATH}."
                            )
                        raise TranscriptionError(
                            f"Downloaded '{self.model_size}', but no complete "
                            "Whisper snapshot was found."
                        )
                    # Passing a size would make WhisperModel resolve its own
                    # snapshot through the Hub, outside the download slot.
                    kwargs["local_files_only"] = True
                    self._model = self._model_factory(
                        str(snapshot.absolute()), **kwargs
                    )
                else:
                    if self._offline_mode:
                        kwargs["local_files_only"] = True
                    if self._model_dir:
                        kwargs["download_root"] = self._model_dir
                    self._model = self._model_factory(self.model_size, **kwargs)
            return self._model

    def _coordinated_download_if_missing(self) -> Path | None:
        snapshot = resolve_cached_whisper_snapshot(self.model_size, self._model_dir)
        if snapshot is not None or self._offline_mode:
            return snapshot
        from ..local_model_download import download_model_via_worker_process
        from ..model_download_coordinator import run_coordinated_download

        # `_is_cancel_requested`, not the raw attribute: a check that raises
        # must never fail the work, and the coordinator re-raises whatever
        # escapes it. The worker process makes the cancel reach the transfer.
        with canceled_download_is_a_cancel():
            run_coordinated_download(
                self.model_size,
                self._model_dir,
                lambda: download_model_via_worker_process(
                    self.model_size,
                    self._model_dir,
                    cancel_check=self._is_cancel_requested,
                ),
                cancel_check=self._is_cancel_requested,
            )
        return resolve_cached_whisper_snapshot(self.model_size, self._model_dir)

    def preload_model(self) -> None:
        """Eagerly load/download the model.  Raises on failure."""
        self._ensure_model()

    @property
    def is_model_loaded(self) -> bool:
        return self._model is not None

    def _normalize_language_mode(self, mode: str) -> str:
        normalized = (mode or DEFAULT_LANGUAGE_MODE).strip().lower()
        supported_modes = language_modes_for_selection("local", self.model_size)
        if normalized not in supported_modes:
            normalized = DEFAULT_LANGUAGE_MODE
        return normalized

    def _language_arg(self) -> str | None:
        # Auto-detect is expressed to faster-whisper as no language hint.
        if self._language_mode == DEFAULT_LANGUAGE_MODE:
            return None
        return self._language_mode

    @staticmethod
    def _build_initial_prompt(custom_vocabulary: str) -> str | None:
        """Build the Whisper ``initial_prompt`` from the custom vocabulary setting.

        Whisper's biasing convention treats ``initial_prompt`` as prior context
        text; a plain comma-separated term list nudges recognition toward those
        terms. Returns ``None`` when no terms are configured so the parameter
        is omitted entirely.
        """
        terms = parse_custom_vocabulary(custom_vocabulary)
        if not terms:
            return None
        return ", ".join(terms)

    def _format_transcription_error(self, exc: Exception) -> str:
        if isinstance(exc, ModuleNotFoundError):
            missing = exc.name or "unknown"
            return (
                f"Missing dependency '{missing}'. "
                "Run `uv sync --group dev` and restart the app."
            )
        msg = str(exc)
        msg_lower = msg.lower()

        # Detect SSL / certificate errors (corporate proxy / Zscaler).
        if _is_ssl_error(exc):
            return (
                "SSL certificate verification failed (likely a corporate "
                "proxy such as Zscaler). The model cannot be downloaded.\n"
                "Fix: set REQUESTS_CA_BUNDLE to your corporate CA .pem, "
                "or download the model on another machine and transfer it.\n"
                f"See {DOC_SSL_PROXY_PATH} for details."
            )

        # Detect HuggingFace Hub connectivity / offline-cache errors
        # (common on corporate machines with restricted internet).
        if "hub" in msg_lower and (
            "snapshot" in msg_lower
            or "internet" in msg_lower
            or "localentrynotfounderror" in msg_lower
        ):
            return (
                "Whisper model is not cached locally and the HuggingFace Hub "
                "is unreachable (common on corporate/restricted networks). "
                "Fix: download the model on a machine with internet access "
                "(run the app once), then copy the folder "
                "%USERPROFILE%\\.cache\\huggingface to this machine. "
                "Alternatively, enable 'Offline mode' in Settings "
                "if the model is already cached."
                f" See {DOC_MODELS_PATH}."
            )
        return msg

    def transcribe_batch(self, audio_source: AudioInput) -> str:
        temp_path: Path | None = None

        try:
            if isinstance(audio_source, bytes):
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
                    # The path is claimed before the write, not after: the
                    # file already exists once `NamedTemporaryFile` returns,
                    # so a write that fails (a full disk, a quota) left
                    # `temp_path` None and the cleanup below skipped a real
                    # file -- once per failed dictation, in %TEMP%, forever.
                    temp_path = Path(handle.name)
                    handle.write(audio_source)
                input_for_model = str(temp_path)
            else:
                input_for_model = str(audio_source)

            self._raise_if_canceled()
            model = self._ensure_model()
            self._raise_if_canceled()
            transcribe_kwargs: dict = {
                "language": self._language_arg(),
                "vad_filter": self.vad_filter,
            }
            if self._initial_prompt:
                transcribe_kwargs["initial_prompt"] = self._initial_prompt
            segments, _info = model.transcribe(input_for_model, **transcribe_kwargs)

            parts = []
            self._raise_if_canceled()
            for segment in segments:
                # Advancing the iterator decodes a segment. Check after it
                # returns and again before advancing it for the next one.
                self._raise_if_canceled()
                text = getattr(segment, "text", "")
                if text:
                    stripped = str(text).strip()
                    if stripped:
                        parts.append(stripped)
                self._raise_if_canceled()

            return " ".join(parts).strip()

        except (ModelNotCachedError, TranscriptionCanceled):
            raise
        except Exception as exc:
            detail = self._format_transcription_error(exc)
            raise TranscriptionError(f"Local transcription failed: {detail}") from exc
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def start_stream(
        self,
        on_partial: StreamingCallback | None = None,
        on_error: StreamingErrorCallback | None = None,
    ) -> None:
        with self._stream_lock:
            if self._stream_active:
                raise TranscriptionError("Streaming session already active.")
            self._stream_generation += 1
            session = _StreamingSession(
                generation=self._stream_generation,
                audio_queue=queue.Queue(),
                on_partial=on_partial,
                on_error=on_error,
            )
            session.result.last_partial_at = time.monotonic()
            self._stream_active = True
            self._stream_session = session
            self._stream_pcm_buffer = session.pcm_buffer

            def run_until_idle() -> None:
                try:
                    self._stream_worker(session)
                finally:
                    session.done.set_result(None)

            thread = threading.Thread(
                target=run_until_idle,
                name="stt_app_stream_worker",
                daemon=True,
            )
            self._stream_thread = thread
        try:
            thread.start()
        except Exception:
            # `_stream_active` was set inside the lock above, so a thread that
            # cannot start left it True for the process lifetime: every later
            # dictation was refused with "Streaming session already active",
            # and `abort_stream` -- the one recovery path -- raised
            # "cannot join thread before it is started" instead of clearing it.
            with self._stream_lock:
                if self._stream_session is session:
                    self._stream_active = False
                    self._stream_session = None
                    self._stream_thread = None
                    self._stream_pcm_buffer = bytearray()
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
            session = self._stream_session if self._stream_active else None
        if session is None:
            raise TranscriptionError("Streaming session is not active.")
        session.audio_queue.put(payload)

    def stop_stream(self) -> str:
        return self.stop_stream_cancellable()

    def stop_stream_cancellable(
        self, cancel_check: Callable[[], bool] | None = None
    ) -> str:
        with self._stream_lock:
            session = self._stream_session if self._stream_active else None
            if session is None:
                raise TranscriptionError("Streaming session is not active.")
            stream_thread = self._stream_thread
            session.cancellation.check = cancel_check

        if stream_thread is None:
            raise TranscriptionError("Streaming session was not initialized correctly.")

        session.audio_queue.put(_STREAM_SENTINEL)
        stream_thread.join()

        with self._stream_lock:
            stream_error = session.result.error
            text = session.result.final_text
            self._reset_stream_fields(session)

        if (
            isinstance(stream_error, TranscriptionCanceled)
            and session.cancellation.observed
        ):
            raise stream_error
        if stream_error is not None:
            detail = self._format_transcription_error(
                stream_error
                if isinstance(stream_error, Exception)
                else Exception(str(stream_error))
            )
            raise TranscriptionError(
                f"Local streaming failed: {detail}"
            ) from stream_error
        return text.strip()

    def abort_stream(self) -> Future[None] | None:
        with self._stream_lock:
            session = self._stream_session if self._stream_active else None
            if session is None:
                return None
            stream_thread = self._stream_thread
            session.cancellation.abort_requested.set()

        session.audio_queue.put(_STREAM_SENTINEL)
        if stream_thread is not None:
            stream_thread.join(timeout=STREAMING_ABORT_JOIN_TIMEOUT_S)

        with self._stream_lock:
            self._reset_stream_fields(session)
        return session.done

    def _reset_stream_fields(self, session: _StreamingSession) -> None:
        """Reset all streaming state. Must be called with ``_stream_lock`` held."""
        if self._stream_session is not session:
            return
        self._stream_active = False
        self._stream_session = None
        self._stream_thread = None
        self._stream_pcm_buffer = bytearray()

    def _notify_stream_error(self, session: _StreamingSession, exc: Exception) -> None:
        with self._stream_lock:
            callback = session.on_error
            if callback is None or session.result.error_reported:
                return
            session.result.error_reported = True

        detail = self._format_transcription_error(exc)
        try:
            callback(f"Local streaming failed: {detail}")
        except Exception:
            pass

    def _stream_worker(self, session: _StreamingSession) -> None:
        """Run the streaming loop, and never end without saying why.

        Only the decode inside `_maybe_emit_partial` and the finalization
        below were guarded. The energy meters, the merge and the buffer append
        were not, so an exception in any of them simply ended the thread:
        `stop_stream` joined a dead worker, found no error and an empty
        `final_text`, and the whole dictation reached the user as "No speech
        detected". A windowed build has no stderr either, so
        `threading.excepthook` printed the traceback nowhere at all.

        Recording the error routes it through the controller's failure path,
        which keeps the live transcript. It is deliberately not re-raised:
        this is the top of a worker thread, so re-raising only writes to that
        same missing stderr.

        Recording it is not enough on its own, and that was the first version
        of this guard. `session.result.error` is read at *stop* time, so until
        the user presses the hotkey nothing on screen changes: the live text
        simply stops advancing, which is indistinguishable from having stopped
        talking. Everything said between the failure and that keypress is
        never decoded and cannot be recovered, and the capture keeps pushing
        ~32 kB/s into a queue nobody drains. `_notify_stream_error` is what
        ends the session there and then; it latches on `error_reported`, so
        an error the decode handler already reported is not reported twice.
        """
        try:
            with session.cancellation.bind(self):
                self._run_stream_worker(session)
        except BaseException as exc:
            if isinstance(exc, TranscriptionCanceled) and session.cancellation.observed:
                session.result.error = exc
                return
            logger.exception("streaming_worker_failed")
            failure = session.result.error
            if failure is None:
                failure = (
                    exc
                    if isinstance(exc, Exception)
                    else RuntimeError(str(exc) or type(exc).__name__)
                )
                session.result.error = failure
            self._notify_stream_error(session, failure)

    def _run_stream_worker(self, session: _StreamingSession) -> None:
        while True:
            if session.cancellation.abort_requested.is_set():
                return
            self._raise_if_canceled()

            item = session.audio_queue.get()
            if item is _STREAM_SENTINEL:
                break

            if isinstance(item, (bytes, bytearray)) and item:
                session.pcm_buffer.extend(item)

            self._maybe_emit_partial(session)

        # Capture abort flag under lock before it can be reset by
        # abort_stream / _reset_stream_fields on another thread.
        if session.cancellation.abort_requested.is_set():
            if session.result.final_text == "":
                session.result.final_text = session.result.merged_text
            return

        try:
            self._raise_if_canceled()
            if self.stream_final_full_pass:
                final_text = self._transcribe_current_stream_buffer(session=session)
            else:
                # Fast finalization: transcribe only the trailing window to
                # cover audio after the last partial, then merge it into the
                # accumulated live text instead of re-transcribing everything.
                # The same silence gate as the partials. Without it a
                # dictation that ends with a few seconds of quiet decoded one
                # last hallucinated window here, and because a hallucination
                # cannot be aligned the merge replaced the entire transcript
                # with it -- the whole dictation lost at the last step.
                # Two ways the trailing window must not be decoded: it is
                # silent, or the pause before it was longer than the window and
                # what little sound it holds is not enough to be speech. The
                # second case is a transient -- a click, a chair creak -- and
                # decoding it produces an invented sentence that, being
                # unalignable, replaces the entire dictation at the last step.
                tail_after_long_pause = (
                    self.stream_partial_window_s > 0
                    and session.result.silent_seconds >= self.stream_partial_window_s
                )
                if self._stream_tail_window_is_silent(session) or (
                    tail_after_long_pause
                    and self.silence_gate_enabled
                    and not self._stream_window_has_speech(
                        session, confirm_with_speech_model=True
                    )
                ):
                    final_text = session.result.merged_text
                else:
                    previous_window_end = session.result.last_window_end
                    tail_text = self._transcribe_current_stream_buffer(
                        max_window_seconds=self.stream_partial_window_s,
                        session=session,
                    )
                    # The trailing window can be disjoint from the last decoded
                    # partial for the same reason one partial can be disjoint
                    # from the one before it, and here it costs the whole
                    # dictation in a single step rather than gradually.
                    disjoint = self._window_shares_no_audio_with_the_last(
                        session,
                        previous_window_end,
                        pause_explains_the_gap=tail_after_long_pause,
                    )
                    final_text = merge_rolling_window_transcript(
                        session.result.merged_text,
                        tail_text,
                        protected_prefix=session.result.segment_floor,
                        # Same rule as the partial path: append only when the
                        # decoded window really holds speech. Reading
                        # `silent_seconds` alone let a transient at the end of a
                        # long pause append an invented sentence.
                        new_segment=(
                            disjoint and self._decoded_window_has_speech(session)
                        )
                        or (
                            tail_after_long_pause
                            and self._stream_window_has_speech(session)
                        ),
                    )
        except Exception as exc:
            session.result.error = exc
            return

        session.result.final_text = final_text

    def _maybe_emit_partial(self, session: _StreamingSession | None = None) -> None:
        if session is None:
            with self._stream_lock:
                session = self._stream_session
        if session is None or session.cancellation.abort_requested.is_set():
            return
        callback = session.on_partial
        now = time.monotonic()
        elapsed = now - session.result.last_partial_at
        min_audio_bytes = int(
            self.stream_partial_min_audio_s * self.stream_sample_rate * 2
        )
        current_size = len(session.pcm_buffer)
        has_new_audio = current_size > session.result.last_partial_size
        should_emit = (
            callback is not None
            and has_new_audio
            and current_size >= min_audio_bytes
            and elapsed >= self.stream_partial_interval_s
        )

        if not should_emit:
            return

        # Do not decode silence. faster-whisper invents words from it — that is
        # why the batch silence gate exists — and here every invented window is
        # unalignable, so it used to replace the whole accumulated transcript.
        new_audio = bytes(session.pcm_buffer[session.result.last_partial_size :])
        quiet_slice = self._stream_slice_is_quiet(new_audio)
        self._warn_once_if_the_room_is_never_quiet(session, quiet_slice)
        if quiet_slice:
            # Tracked even when the gate is switched off: `silent_seconds` also
            # drives the pause detection below, and wiring two behaviours to one
            # checkbox meant disabling the gate silently disabled that too.
            session.result.silent_seconds += len(new_audio) / (
                self.stream_sample_rate * 2
            )
            if self.silence_gate_enabled:
                session.result.last_partial_at = time.monotonic()
                session.result.last_partial_size = len(session.pcm_buffer)
                return

        # A pause longer than the window means the coming window shares no
        # audio with what is already transcribed, so it cannot be aligned. That
        # is the most dangerous input there is: the window is mostly silence,
        # which is exactly what makes the model invent words. So measure the
        # window that will ACTUALLY be decoded -- not the slice that just
        # arrived -- and require real speech in it, which a keyboard click or a
        # chair creak cannot fake.
        pause_exceeded_window = (
            self.stream_partial_window_s > 0
            and session.result.silent_seconds >= self.stream_partial_window_s
        )
        new_segment = False
        if pause_exceeded_window:
            # With the gate on, a refusal skips the decode, so the speech
            # model may refuse too; with it off, the answer only chooses
            # append over replace, and a refusal there would discard text
            # (`_stream_window_has_speech` says why).
            new_segment = self._stream_window_has_speech(
                session, confirm_with_speech_model=self.silence_gate_enabled
            )
            if not new_segment and self.silence_gate_enabled:
                # Too little speech to append on trust -- and too little to
                # trust a replace either. A transient ending a long pause would
                # otherwise decode to an invented sentence that, being
                # unalignable, wipes the real transcript. Skip it and keep
                # counting the pause.
                logger.debug(
                    "stream_window_after_pause_skipped: too little speech to "
                    "decode a window that cannot be aligned."
                )
                session.result.last_partial_at = time.monotonic()
                session.result.last_partial_size = len(session.pcm_buffer)
                return
        if not quiet_slice:
            # Reset only on audio that actually carried sound. Resetting
            # unconditionally meant that with the gate switched off the
            # counter was incremented and zeroed on the same call, so it
            # never accumulated, `pause_exceeded_window` was never true, and
            # the pause handling was silently dead -- the exact coupling the
            # decoupling above was meant to remove.
            session.result.silent_seconds = 0.0

        previous_window_end = session.result.last_window_end
        try:
            text = self._transcribe_current_stream_buffer(
                max_window_seconds=self.stream_partial_window_s,
                session=session,
            )
        except Exception as exc:
            if isinstance(exc, TranscriptionCanceled) and session.cancellation.observed:
                raise
            was_aborted = session.cancellation.abort_requested.is_set()
            session.result.error = exc
            session.cancellation.abort_requested.set()
            if not was_aborted:
                self._notify_stream_error(session, exc)
            return

        if session.cancellation.abort_requested.is_set():
            return
        previous_text = session.result.merged_text
        if self._window_shares_no_audio_with_the_last(
            session,
            previous_window_end,
            # Captured before the reset a few lines up: a pause that has just
            # ended has already zeroed `silent_seconds`, and that is exactly
            # the case whose gap is silence rather than lost speech.
            pause_explains_the_gap=pause_exceeded_window,
        ):
            # The pause case reached by the other road, and proven rather than
            # measured: nothing already transcribed can be revised by a window
            # that shares none of its audio, and there is no seam to search
            # for. Pinning the floor below is what turns the replace into an
            # append; `new_segment` only skips a search that cannot succeed --
            # and that search does sometimes succeed by coincidence, on words
            # the two windows happen to share, which swallows the window
            # instead of appending it.
            #
            # Appending on trust still requires the same proof the pause route
            # demands: that the decoded window really holds speech. Without
            # it this route was the one unguarded append in the design. A
            # decode near RTF 1 makes every increment ~8 s long, so a single
            # keystroke in it defeats `_stream_slice_is_quiet` (a peak
            # measure), `silent_seconds` resets, the pause route never runs,
            # and a mostly-silent window is decoded, invented, appended AND
            # pinned as the floor -- once per decode, growing linearly.
            # Measured over five whisper-typical silence hallucinations: 23
            # words against the 5 a bounded replace keeps. A window that
            # cannot be shown to hold speech falls through to that bounded
            # replace instead.
            new_segment = new_segment or self._decoded_window_has_speech(session)
        if new_segment:
            # Everything up to here is closed off: the pause proved no later
            # window shares audio with it.
            #
            # Known limitation: if an admitted transient produced a
            # hallucination in the previous segment, the pause pins it and no
            # later window can remove it. Bounded junk that stays beats real
            # text that disappears.
            session.result.segment_floor = previous_text
        merge = merge_rolling_window(
            previous_text,
            text,
            new_segment=new_segment,
            protected_prefix=session.result.segment_floor,
        )
        session.result.merged_text = merge.text
        # Advance the floor when a window ALIGNED with what came before and
        # actually added something. Both halves are load-bearing:
        #
        # - Aligning is the corroboration: two overlapping windows agreed on
        #   the seam. Inferring that from `startswith` was wrong in both
        #   directions -- once a floor exists the replace branch also returns
        #   text starting with `previous`, which is what let junk be pinned.
        # - Requiring growth is what stops the ratchet. Whisper repeats the
        #   same invented phrase across windows that share 96% of their audio,
        #   and two identical windows "align" trivially. Pinning that made the
        #   phrase permanent, and the next drift appended a fresh one after
        #   it: measured at 53 words from 4 of real speech, growing
        #   linearly with the pause. A repeat leaves the text unchanged, so
        #   requiring growth skips exactly that case while real speech, which
        #   adds words, advances normally.
        if previous_text and merge.aligned and merge.text != previous_text:
            session.result.segment_floor = previous_text

        # Emit the *merged* transcript, not the raw window. The controller kept
        # its own copy of this merge over raw windows, so the same stitching ran
        # twice and could disagree; and a raw window never contains the text
        # already inserted, which froze live insertion for the rest of the
        # session once the locked prefix no longer matched.
        self._raise_if_canceled()
        if callback is not None and session.result.merged_text.strip():
            try:
                callback(session.result.merged_text)
            except Exception:
                # Swallowed on purpose -- one failed delivery must not end the
                # dictation, and the next partial carries the merged text
                # again. But not silently: this callback is what puts live
                # text on screen and into the document, so failing it
                # without a log makes a dead live-insertion path
                # indistinguishable from a user who simply stopped talking.
                if not session.result.partial_callback_failed:
                    session.result.partial_callback_failed = True
                    logger.exception(
                        "Streaming partial callback failed; live text is not "
                        "being delivered. Logged once per session."
                    )

        session.result.last_partial_at = time.monotonic()
        session.result.last_partial_size = len(session.pcm_buffer)

    def _trailing_window(
        self,
        session: _StreamingSession,
        max_window_seconds: float | None,
    ) -> tuple[bytes, int, int]:
        """The trailing window of the buffer, and the byte range it covers.

        Copies only the window. `bytes(pcm_buffer)` copies the whole recording,
        which grows without bound: measured at 16 kHz mono, 0.21 ms for one
        minute of audio, 0.93 ms for five and 3.14 ms for fifteen, against a
        flat 0.10 ms here -- and a partial runs every ~350 ms, taking up to
        three of these copies when the pause branch also measures the window.

        The end is read once and both the slice and the reported range use it,
        so the offsets describe exactly the bytes returned even though the
        capture thread keeps appending to the buffer.
        """
        buffer = session.pcm_buffer
        end = len(buffer)
        start = 0
        if max_window_seconds is not None and max_window_seconds > 0:
            max_bytes = int(max_window_seconds * self.stream_sample_rate * 2)
            if max_bytes > 0 and end > max_bytes:
                start = end - max_bytes
        return bytes(buffer[start:end]), start, end

    def _window_shares_no_audio_with_the_last(
        self,
        session: _StreamingSession,
        previous_window_end: int,
        *,
        pause_explains_the_gap: bool,
    ) -> bool:
        """Did the previous window's audio scroll fully out of this one?

        A decode that takes about as long as the window itself -- a large model
        on a slow machine, RTF near 1 -- advances the trailing window by more
        than its own length, so consecutive windows are disjoint. Nothing else
        notices: with continuous speech `silent_seconds` never accumulates, so
        no pause ever pins `segment_floor`, and the unalignable window then
        replaced the *entire* accumulated transcript. Measured with an 8 s
        window and 9 s between decodes: "erster teil der nachricht" became
        "und dann kam etwas ganz anderes", i.e. everything but the last window
        was lost, however long the dictation had been.

        The speech in the gap between two disjoint windows was never decoded
        and is gone either way. This only stops that from taking the rest of
        the transcript with it.

        Takes the previous end as an argument because the decode has already
        overwritten `last_window_end` by the time the caller can ask.

        ``pause_explains_the_gap`` separates the two causes, and only one of
        them is a defect. A slow decode leaves undecoded *speech* in the gap.
        A pause leaves undecoded *silence*: the gate returns before the decode,
        so `last_window_end` stops advancing while the buffer keeps growing,
        and any pause longer than the window makes the next one disjoint with
        nothing having been slow at all. Warning there stated three false
        things -- that a partial took longer than the window, that this is why
        they no longer overlap, and that speech was lost -- and because the
        warning latches, an ordinary thinking pause consumed it and the real
        RTF-near-1 condition could never be reported again in that session.
        """
        if previous_window_end <= 0:
            return False
        if session.result.last_window_start < previous_window_end:
            return False
        if not pause_explains_the_gap and not session.result.slow_decode_warned:
            session.result.slow_decode_warned = True
            logger.warning(
                "streaming_decode_slower_than_window: a partial took longer "
                "than stream_partial_window_s=%.1f s, so consecutive windows "
                "no longer overlap and the speech between them is lost. "
                "Choose a smaller model or use batch mode.",
                self.stream_partial_window_s,
            )
        return True

    def _pcm_has_enough_speech_to_append(self, pcm: bytes) -> bool:
        """Is there enough speech in ``pcm`` to append it without a seam?

        Unmeasurable audio returns ``None`` from the meter and is refused:
        appending is the risky direction, so "cannot tell" must fall back to
        the safe aligning path.
        """
        if not pcm:
            return False
        speech_seconds = measure_longest_speech_run_s(
            pcm,
            self.stream_sample_rate,
            self.silence_gate_threshold,
            window_ms=STREAMING_SPEECH_RUN_WINDOW_MS,
        )
        if speech_seconds is None:
            return False
        return speech_seconds >= STREAMING_NEW_SEGMENT_MIN_SPEECH_S

    def _speech_model_refuses(self, pcm: bytes) -> bool:
        """Does the Silero speech model confidently find no speech in ``pcm``?

        Loudness cannot tell a desk thump, fast typing or a loud room from a
        short word -- they measure the same energy run -- and the speech
        model can: config.py holds the measurements behind
        SILERO_STREAM_MIN_PROBABILITY. False whenever the model cannot
        answer (no graph, a stream rate other than 16 kHz, a failed run):
        this check may only take an admission away, never make one, and a
        check that did not run must not refuse. About 13 ms for an 8 s
        window.
        """
        measured = silero_vad.measure_speech_pcm16(pcm, self.stream_sample_rate)
        return (
            measured is not None
            and measured.max_probability < SILERO_STREAM_MIN_PROBABILITY
        )

    def _stream_window_has_speech(
        self, session: _StreamingSession, *, confirm_with_speech_model: bool = False
    ) -> bool:
        """Does the window about to be decoded hold enough speech to append?

        Asked *before* the decode, so the trailing window is the one that will
        be decoded a moment later.

        ``confirm_with_speech_model`` adds the Silero check on top of the
        energy run. Pass it only where a refusal means "do not decode this
        window" -- the post-pause skip and the finalizer's dropped tail, both
        with the silence gate on -- and never where the answer chooses
        between appending and replacing: there a refusal turns the append
        into a replace, and a replace discards real text already
        transcribed. Measured on the finalizer's disjoint route: a thump the
        model rightly refused replaced "erster teil der nachricht" with the
        hallucination decoded from it, where energy alone had kept the
        dictation and appended the junk.
        """
        snapshot, _start, _end = self._trailing_window(
            session, self.stream_partial_window_s
        )
        if not self._pcm_has_enough_speech_to_append(snapshot):
            return False
        return not (confirm_with_speech_model and self._speech_model_refuses(snapshot))

    def _decoded_window_has_speech(self, session: _StreamingSession) -> bool:
        """The same question about the window that was ALREADY decoded.

        Asked after the decode, which is the only moment the disjointness of
        two windows can be known -- and by then the trailing window is no
        longer the decoded one: the capture thread kept appending for the
        whole decode, which on this path lasted longer than the window itself,
        so `_stream_window_has_speech` would measure audio the model never
        saw. The recorded byte range is exact.
        """
        start = int(session.result.last_window_start)
        end = int(session.result.last_window_end)
        if end <= start:
            return False
        return self._pcm_has_enough_speech_to_append(
            bytes(session.pcm_buffer[start:end])
        )

    def _warn_once_if_the_room_is_never_quiet(
        self, session: _StreamingSession, quiet_slice: bool
    ) -> None:
        """Say so when the noise floor disables the pause machinery entirely.

        Everything here keys off `silence_gate_threshold`. In a room whose
        floor sits above it -- a fan, HVAC, an open window, or a microphone
        boosted by 10-30 dB in Windows -- no slice is ever quiet, so
        `silent_seconds` never accumulates, `new_segment` never fires and the
        pause never closes off a segment. Nothing else surfaces that.

        The condition is ROLLING, not "no quiet slice ever". A latching flag
        was tried and was wrong twice over: every session starts with a
        moment of silence between the hotkey and the first word, which
        disabled the warning for good, and a fan that starts mid-dictation --
        exactly the case worth reporting -- was never reported at all.
        """
        if quiet_slice:
            session.result.loud_since = None
            return
        now = time.monotonic()
        if session.result.loud_since is None:
            session.result.loud_since = now
            return
        if now - session.result.loud_since < _NOISE_FLOOR_WARN_AFTER_S:
            return
        # Reset the window so a long dictation reports at most once per
        # stretch rather than on every partial.
        session.result.loud_since = now
        if session.result.noise_floor_warned:
            return
        session.result.noise_floor_warned = True
        logger.warning(
            "streaming_noise_floor_above_gate: no audio below "
            "silence_gate_threshold=%.4f for %.0f s. If the room really is "
            "this loud, pause detection and the segment protection are "
            "inactive -- raise the threshold in Settings > Audio "
            "or reduce microphone gain. Continuous speech without a pause "
            "looks the same from here.",
            self.silence_gate_threshold,
            _NOISE_FLOOR_WARN_AFTER_S,
        )

    def _stream_slice_is_quiet(self, pcm_bytes: bytes) -> bool:
        """Is this stretch of stream audio below the speech threshold?

        Deliberately independent of ``silence_gate_enabled``: the caller uses
        the answer both to skip decoding (which the setting controls) and to
        measure how long the pause has been (which it must not).

        Unmeasurable audio returns ``None`` from the meter and is never treated
        as quiet -- refusing to decode something that could not be measured
        would drop real speech.
        """
        level = measure_peak_windowed_rms_pcm(pcm_bytes, self.stream_sample_rate)
        return level is not None and level < self.silence_gate_threshold

    def _stream_audio_is_silent(self, pcm_bytes: bytes) -> bool:
        """Whether the gate should skip decoding this audio."""
        if not self.silence_gate_enabled:
            return False
        return self._stream_slice_is_quiet(pcm_bytes)

    def _stream_tail_window_is_silent(self, session: _StreamingSession) -> bool:
        """Measure exactly the trailing window the finalizer would decode."""
        snapshot, _start, _end = self._trailing_window(
            session, self.stream_partial_window_s
        )
        if not snapshot:
            return False
        return self._stream_audio_is_silent(snapshot)

    def _transcribe_current_stream_buffer(
        self,
        max_window_seconds: float | None = None,
        *,
        session: _StreamingSession | None = None,
    ) -> str:
        if session is None:
            with self._stream_lock:
                current = self._stream_session
                snapshot = bytes(
                    current.pcm_buffer
                    if current is not None
                    else self._stream_pcm_buffer
                )
            if not snapshot:
                return ""
            if max_window_seconds is not None and max_window_seconds > 0:
                max_bytes = int(max_window_seconds * self.stream_sample_rate * 2)
                if max_bytes > 0 and len(snapshot) > max_bytes:
                    snapshot = snapshot[-max_bytes:]
            return self.transcribe_batch(
                pcm16_wav_bytes(snapshot, self.stream_sample_rate)
            )
        snapshot, window_start, window_end = self._trailing_window(
            session, max_window_seconds
        )
        if not snapshot:
            return ""
        # Recorded here rather than computed by the caller: the capture thread
        # keeps appending, so a length read before this call gives a window
        # start earlier than the real one -- the direction that reports an
        # overlap where there is none.
        session.result.last_window_start = window_start
        session.result.last_window_end = window_end
        return self.transcribe_batch(pcm16_wav_bytes(snapshot, self.stream_sample_rate))
