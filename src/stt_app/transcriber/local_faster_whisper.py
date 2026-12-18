from __future__ import annotations

import errno
import fnmatch
import logging
import os
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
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
    MODEL_REPO_MAP,
    NEVER_DOWNLOAD_LABEL,
    PINNED_MODEL_FILES,
    RETIRED_LOCAL_MODEL_REPOS,
    VALID_MODEL_SIZES,
    language_modes_for_selection,
    parse_custom_vocabulary,
)
from ..local_model_download import ModelDownloadError
from ..model_download_coordinator import cache_directory_key
from ..model_download_progress import MirrorHook, ProgressHook
from ..ssl_utils import is_ssl_error as _is_ssl_error
from .base import (
    AudioInput,
    ITranscriber,
    ModelNotCachedError,
    TranscriptionCanceled,
    TranscriptionError,
    canceled_download_is_a_cancel,
)
from .local_webgpu_asr import default_hf_cache_dir
from .pinned_model_download import PINNED_HUB_STAGING, download_pinned_snapshot

logger = logging.getLogger(__name__)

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
    """Return the download's cache root for the flat ONNX or Whisper layout."""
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


def _walk_download_root(root: Path) -> Iterator[tuple[Path, list[str]]]:
    """List cache directories and files without following junctions or symlinks.

    `Path.rglob` walks through NTFS junctions, including when pruning empty
    directories. Skip redirected roots and prune links before descending.
    """
    if root.is_symlink() or os.path.isjunction(root):
        return
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [
            name
            for name in dirnames
            if not os.path.isjunction(os.path.join(dirpath, name))
            and not os.path.islink(os.path.join(dirpath, name))
        ]
        yield Path(dirpath), filenames


def _partials_below(
    root: Path, patterns: tuple[str, ...], *, discard_staging: bool
) -> Iterator[Path]:
    """Find partials, including every staged Hub file on explicit cancel."""
    staging_dirs: set[Path] = set()
    for directory, filenames in _walk_download_root(root):
        if discard_staging and (
            directory.parts[-2:] == PINNED_HUB_STAGING
            or directory.parent in staging_dirs
        ):
            staging_dirs.add(directory)
        yield from (
            directory / name
            for name in filenames
            if directory in staging_dirs
            or any(fnmatch.fnmatch(name, pattern) for pattern in patterns)
        )


def _remove_partials_under(
    root: Path, patterns: tuple[str, ...], *, discard_staging: bool = False
) -> IncompleteCleanup:
    """Remove matching partials and, on cancel, unpublished Hub files.

    Shared by the user-driven cleanup, which sweeps every candidate cache root
    for both suffixes, and by `remove_orphaned_hub_partials`, which clears
    huggingface_hub's own suffix out of the one directory a download is about
    to write into. Neither prunes directories here.
    """
    removed_files = 0
    removed_bytes = 0
    left_files = 0
    # Every file gets its first attempt before the one pause, so the pause is
    # paid once per sweep and not once per refused file (50 held partials took
    # 0.53 s with a pause each).
    refused: list[tuple[Path, int, int | None]] = []
    for path in _partials_below(root, patterns, discard_staging=discard_staging):
        try:
            info = path.stat(follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        size = info.st_size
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
    discard_staging: bool = True,
) -> IncompleteCleanup:
    """Remove partial files and optionally discard finished Hub staging files."""
    if destination_only:
        root = download_destination_dir(model_name, model_dir)
        if root is None:
            return IncompleteCleanup()
        return _remove_partials_under(
            root, _ALL_PARTIAL_PATTERNS, discard_staging=discard_staging
        )

    removed_files = 0
    removed_bytes = 0
    left_files = 0
    for root in _model_cache_dirs(model_name, model_dir):
        cleanup = _remove_partials_under(
            root, _ALL_PARTIAL_PATTERNS, discard_staging=discard_staging
        )
        removed_files += cleanup.removed_files
        removed_bytes += cleanup.removed_bytes
        left_files += cleanup.left_files

        for directory in reversed([path for path, _ in _walk_download_root(root)]):
            try:
                directory.rmdir()
            except OSError:
                continue
    return IncompleteCleanup(removed_files, removed_bytes, left_files)


def remove_orphaned_hub_partials(
    model_name: str,
    destination: Path,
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

    Sweep only `*.incomplete` in the selected download root. The ModelScope
    mirror resumes its `*.ms-part` files. Keep the directories for the retry.

    Never raises, and never counts what it did not do. A partial that cannot
    be removed -- a foreign tool really is fetching the same model into the
    same directory -- is left and counted, and the download starts anyway.
    """
    try:
        cleanup = _remove_partials_under(destination, _HUB_PARTIAL_PATTERNS)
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


def download_model_snapshot(
    model_name: str,
    model_dir: str = "",
    *,
    progress_hook: ProgressHook | None = None,
    mirror_hook: MirrorHook | None = None,
) -> str:
    """Fetch and verify one model for the app worker or the offline CLI."""
    if model_name in LOCAL_ONNX_MODEL_SIZES:
        from .local_webgpu_asr import download_webgpu_model_snapshot

        return download_webgpu_model_snapshot(
            model_name, model_dir, progress_hook=progress_hook, mirror_hook=mirror_hook
        )

    destination = download_destination_dir(model_name, model_dir)
    if destination is None:
        raise ValueError(f"Unknown model '{model_name}'.")
    return download_pinned_snapshot(
        model_name,
        _pinned_snapshot_path(destination, model_name),
        cleanup_root=destination,
        progress_hook=progress_hook,
        mirror_hook=mirror_hook,
    )


def _pinned_snapshot_path(cache_dir: Path, model_name: str) -> Path:
    # An upstream cache can already have an incomplete SHA-named snapshot
    # with symlinks into blobs/. Keep app-published files in their own snapshot.
    return cache_dir / "snapshots" / f"stt-{PINNED_MODEL_FILES[model_name].revision}"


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
IMPORT_STAGING_PREFIX = ".import-incomplete-"


def _snapshot_path_is_absent(error: OSError) -> bool:
    # A missing target or a symlink loop is an unusable cache entry. On
    # Windows a symlink loop can report ERROR_CANT_RESOLVE_FILENAME (1921).
    return (
        isinstance(error, (FileNotFoundError, NotADirectoryError))
        or error.errno == errno.ELOOP
        or getattr(error, "winerror", None) == 1921
    )


def _snapshot_entry_is_file(path: Path, *, strict: bool) -> bool:
    if not strict:
        return path.is_file()
    try:
        # Follow the links into blobs/ and preserve errors Path.is_file()
        # can suppress, including a failure to stat the link target.
        return stat.S_ISREG(path.stat().st_mode)
    except OSError as exc:
        if _snapshot_path_is_absent(exc):
            return False
        raise


def _snapshot_is_complete(
    directory: Path, model_name: str, *, strict: bool = False
) -> bool:
    return not directory.name.startswith(
        IMPORT_STAGING_PREFIX
    ) and not _snapshot_missing(directory, model_name, strict=strict)


def _snapshot_missing(
    directory: Path, model_name: str, *, strict: bool = False
) -> list[str]:
    """The files `WhisperModel` needs that `directory` lacks, sorted."""
    required = set(_SNAPSHOT_REQUIRED_FILES)
    if model_name in PREPROCESSOR_CONFIG_MODELS:
        required.add("preprocessor_config.json")
    try:
        files = {
            entry.name
            for entry in directory.iterdir()
            if entry.name in required
            or entry.name.startswith(_SNAPSHOT_VOCABULARY_PREFIX)
            if _snapshot_entry_is_file(entry, strict=strict)
        }
    except OSError as exc:
        if strict and not _snapshot_path_is_absent(exc):
            raise
        files = set()
    missing = sorted(required - files)
    if not any(name.startswith(_SNAPSHOT_VOCABULARY_PREFIX) for name in files):
        missing.append(f"{_SNAPSHOT_VOCABULARY_PREFIX}*")
    return missing


def _valid_model_snapshot(
    cache_dir: Path, model_name: str, *, strict: bool = False
) -> Path | None:
    """Find a loadable app snapshot or a complete legacy snapshot.

    An interrupted update can leave the ref pointing at an incomplete snapshot.
    A complete older one can still be loaded directly without network access.
    """
    snapshots_dir = cache_dir / "snapshots"
    if model_name in PINNED_MODEL_FILES:
        current = _pinned_snapshot_path(cache_dir, model_name)
        if _snapshot_is_complete(current, model_name, strict=strict):
            return current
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
        if _snapshot_is_complete(current, model_name, strict=strict):
            return current

    try:
        for snapshot in sorted(snapshots_dir.iterdir()):
            if _snapshot_is_complete(snapshot, model_name, strict=strict):
                return snapshot
    except OSError as exc:
        if strict and not _snapshot_path_is_absent(exc):
            raise
    return None


def _has_valid_model_snapshot(
    cache_dir: Path, model_name: str, *, strict: bool = False
) -> bool:
    return _valid_model_snapshot(cache_dir, model_name, strict=strict) is not None


def resolve_cached_whisper_snapshot(
    model_name: str, model_dir: str = ""
) -> Path | None:
    destination = download_destination_dir(model_name, model_dir)
    if destination is None:
        return None
    return _valid_model_snapshot(destination, model_name)


def find_cached_models(model_dir: str = "", *, strict: bool = False) -> list[str]:
    """Scan HF cache (and optional custom model_dir) for cached models.

    Returns short model names (e.g. ``["large-v3", "parakeet-tdt-0.6b-v3"]``) in
    the canonical order of ``VALID_MODEL_SIZES``.

    The two families answer the question differently, because they *load*
    differently. The faster-whisper loader takes a complete snapshot from the
    `models--<repo>` layout under its one configured cache root, the default
    when Model Dir is empty. The inventory looks in the same directory.
    Strict scans propagate failures to list snapshots or stat their files.

    The ONNX models are delegated to `find_cached_webgpu_models`, which
    validates each model's own required file list and deliberately does accept
    the other roots and the legacy layout that
    `resolve_cached_webgpu_model_path` also searches.
    """
    found: set[str] = set()

    for short_name in FASTER_WHISPER_MODEL_SIZES:
        destination = download_destination_dir(short_name, model_dir)
        if destination is not None and _has_valid_model_snapshot(
            destination, short_name, strict=strict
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
        # The inventory worker must distinguish a broken scanner from a
        # genuinely empty cache. Interactive callers can still use Whisper.
        if strict:
            raise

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

        except ModelDownloadError as exc:
            raise TranscriptionError(str(exc)) from exc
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
