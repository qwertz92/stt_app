from __future__ import annotations

import fnmatch
import logging
import os
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from .. import local_runtime_support
from ..config import (
    DEFAULT_CUSTOM_VOCABULARY,
    DEFAULT_FASTER_WHISPER_MODEL_SIZE,
    DEFAULT_LANGUAGE_MODE,
    DOC_MODELS_PATH,
    DOC_SSL_PROXY_PATH,
    FASTER_WHISPER_MODEL_SIZES,
    LOCAL_ONNX_MODEL_SIZES,
    MODEL_FOLDER_LABEL,
    MODEL_REPO_MAP,
    MODELS_WITHOUT_MODELSCOPE_MIRROR,
    NEVER_DOWNLOAD_LABEL,
    RETIRED_LOCAL_MODEL_REPOS,
    VALID_MODEL_SIZES,
    language_modes_for_selection,
    parse_custom_vocabulary,
)
from ..model_download_coordinator import cache_directory_key
from ..model_download_progress import (
    MirrorHook,
    ProgressHook,
    completed_download_bytes,
    hub_progress_tqdm_class,
    offset_progress_hook,
    report_unknown_download_progress,
)
from ..ssl_utils import is_ssl_error as _is_ssl_error
from .base import (
    AudioInput,
    ITranscriber,
    ModelNotCachedError,
    TranscriptionCanceled,
    TranscriptionError,
    canceled_download_is_a_cancel,
)
from .local_webgpu_asr import HubFolderIncomplete, default_hf_cache_dir

logger = logging.getLogger(__name__)

_DOWNLOAD_ALLOW_PATTERNS: list[str] = [
    "config.json",
    "preprocessor_config.json",
    "model.bin",
    "tokenizer.json",
    "vocabulary.*",
]

# --- HuggingFace repo mapping (imported from config) ---
_MODEL_REPO_MAP = MODEL_REPO_MAP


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


def format_model_download_error(
    model_name: str, exc: Exception, *, mirror_note: str = ""
) -> str:
    """The text for a failed download. `mirror_note` says what the ModelScope
    hosts that were really asked answered; without one the text names none."""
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
        asked = f" (on ModelScope: {mirror_note})" if mirror_note else ""
        return (
            f"'{model_name}' could not be downloaded: Hugging Face is not "
            "reachable from this machine and this model has no ModelScope "
            f"mirror yet{asked}, so there is no second source to fall back to. "
            "Download it on an unrestricted machine and point "
            f"'{MODEL_FOLDER_LABEL}' at it, pick a mirrored model, or ask IT "
            "to allow huggingface.co. See "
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
    mirror_hook: MirrorHook | None = None,
) -> str:
    """Fetch one model, optionally reporting its byte counts.

    `progress_hook` is how the download worker turns huggingface_hub's own
    accounting into the percentage the UI shows; see
    `model_download_progress.hub_progress_tqdm_class`. Without one nothing is
    measured and no bar is installed, which is the call `scripts/download_model.py`
    makes. The transcribers' own load-path downloads run in the worker process
    (`local_model_download.download_model_via_worker_process`), which passes a
    hook but does not display it. `mirror_hook` hears the ModelScope host when
    one takes over from a failed Hugging Face download.

    The two pieces of housekeeping below run either way, because both are
    about the download itself rather than about reporting it.
    """
    if model_name in LOCAL_ONNX_MODEL_SIZES:
        from .local_webgpu_asr import download_webgpu_model_snapshot

        return download_webgpu_model_snapshot(
            model_name,
            model_dir,
            progress_hook=progress_hook,
            mirror_hook=mirror_hook,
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
        path = str(snapshot_download(repo_id, **kwargs))
        # huggingface_hub 2.6.0 returns the snapshot `refs/main` names as it
        # is when it cannot reach the Hub (`HubFolderIncomplete`).
        missing = _snapshot_missing(Path(path), model_name)
        if missing:
            raise HubFolderIncomplete(missing)
        return path
    except Exception as exc:
        return _download_faster_whisper_via_modelscope(
            repo_id,
            model_dir,
            model_name,
            exc,
            progress_hook=progress_hook,
            mirror_hook=mirror_hook,
        )


def _download_faster_whisper_via_modelscope(
    repo_id: str,
    model_dir: str,
    model_name: str,
    hf_error: Exception,
    *,
    progress_hook: ProgressHook | None = None,
    mirror_hook: MirrorHook | None = None,
) -> str:
    """Fall back to ModelScope when Hugging Face is unreachable.

    Corporate proxies (e.g. Zscaler) may block Hugging Face wholesale.
    modelscope.cn hosts the same repo IDs and serves the weights from its own
    CDN. These models are not hash-checked against a table, so only
    modelscope.cn (or the user's override) is asked, never modelscope.ai
    (`modelscope_mirror.modelscope_endpoints`). The files are written into the
    standard Hugging Face hub cache layout so faster-whisper resolves them
    exactly like a real download.
    """
    from . import modelscope_mirror as ms

    failed = ms.without_full_stop(format_model_download_error(model_name, hf_error))
    if not ms.modelscope_fallback_enabled():
        raise RuntimeError(f"{failed}. {ms.SWITCHED_OFF_TEXT}") from hf_error
    attempts: list[ms.CopyAttempt] = []
    copy = ms.find_repo(repo_id, attempts)
    if copy is None:
        raise RuntimeError(
            f"{failed}. {ms.unchecked_miss_text(attempts)}"
        ) from hf_error

    cache_dir = (
        model_dir.strip() if model_dir and model_dir.strip() else default_hf_cache_dir()
    )
    logger.warning(
        "Hugging Face download failed for %s (%s); downloading from ModelScope "
        "%s (%s).",
        repo_id,
        hf_error,
        copy.host,
        copy.repo_id,
    )
    if mirror_hook is not None:
        mirror_hook(copy.host)
    # The mirror has no progress hook, so the last reported figure would have
    # stayed frozen on screen for the whole transfer. Retire it: the mirror
    # writes its files sequentially into the destination, which is exactly the
    # case directory growth measures correctly.
    report_unknown_download_progress(progress_hook)
    try:
        path = ms.download_faster_whisper_to_cache(
            copy.repo_id,
            cache_dir,
            allow_patterns=_DOWNLOAD_ALLOW_PATTERNS,
            endpoint=copy.endpoint,
        )
    except Exception as ms_error:
        raise RuntimeError(
            f"Model download for '{model_name}' failed on Hugging Face "
            f"({hf_error}) and on ModelScope {copy.host} ({ms_error})."
        ) from ms_error
    logger.info("Downloaded %s from ModelScope %s.", repo_id, copy.host)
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
PREPROCESSOR_CONFIG_MODELS = frozenset({"large-v3", "large-v3-turbo"})


def _snapshot_is_complete(directory: Path, model_name: str) -> bool:
    return not _snapshot_missing(directory, model_name)


def _snapshot_missing(directory: Path, model_name: str) -> list[str]:
    """The files `WhisperModel` needs that `directory` lacks, sorted; a
    folder that cannot be listed lacks all of them."""
    required = set(_SNAPSHOT_REQUIRED_FILES)
    if model_name in PREPROCESSOR_CONFIG_MODELS:
        required.add("preprocessor_config.json")
    try:
        files = {entry.name for entry in directory.iterdir() if entry.is_file()}
    except OSError:
        files = set()
    missing = sorted(required - files)
    if not any(name.startswith(_SNAPSHOT_VOCABULARY_PREFIX) for name in files):
        missing.append(f"{_SNAPSHOT_VOCABULARY_PREFIX}*")
    return missing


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
        self._model_factory = model_factory or _default_model_factory
        self._model = None
        self._model_lock = threading.Lock()
        self._offline_mode = offline_mode
        self._model_dir = (model_dir or "").strip()
        self._initial_prompt = self._build_initial_prompt(custom_vocabulary)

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
                                f'locally. Turn off "{NEVER_DOWNLOAD_LABEL}" or '
                                f"download it first. See {DOC_MODELS_PATH}."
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
                f"Alternatively, enable '{NEVER_DOWNLOAD_LABEL}' in Settings "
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
