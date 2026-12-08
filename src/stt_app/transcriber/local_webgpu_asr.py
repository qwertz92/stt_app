from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import stat
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..config import (
    DEFAULT_LANGUAGE_MODE,
    DOC_MODELS_PATH,
    FLUID_SPEECH_PRO_MODEL_SIZE,
    GRANITE_CTC_MODEL_SIZE,
    LOCAL_ONNX_MODEL_PRECISION,
    LOCAL_ONNX_MODEL_SIZES,
    LOCAL_WEBGPU_AUTO_DEVICE_ORDER,
    LOCAL_WEBGPU_DEVICE_POLICIES,
    LOCAL_WEBGPU_MODEL_SIZES,
    MODEL_FOLDER_LABEL,
    MODEL_REPO_MAP,
    MODELS_WITHOUT_MODELSCOPE_MIRROR,
    NEVER_DOWNLOAD_LABEL,
    PARAKEET_MODEL_SIZE,
    PINNED_MODEL_FILES,
    TRAY_MESSAGE_MAX_CHARS,
    PinnedModelFiles,
    effective_preferred_device,
    language_modes_for_selection,
    modelscope_mirror_repos,
)
from ..local_model_download import download_model_via_worker_process
from ..model_download_coordinator import run_coordinated_download
from ..model_download_progress import (
    MirrorHook,
    ProgressHook,
    completed_download_bytes,
    hub_progress_tqdm_class,
    offset_progress_hook,
    report_unknown_download_progress,
)
from ..process_tree import no_window_flags
from . import _node_packages
from ._audio_decode import is_native_riff_wav, write_normalized_wav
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

_STDERR_MAX_LINES = 256
_MAX_NON_JSON_MESSAGES = 8


class _RuntimeProtocolError(TranscriptionError):
    """The child protocol is no longer safe to reuse."""


@dataclass(frozen=True)
class _NodeProcessState:
    """Reader state that must never be shared across child generations."""

    process: subprocess.Popen[str]
    stdout_queue: queue.Queue[str]
    stderr_lines: deque[str]
    stderr_lock: threading.Lock = field(
        default_factory=threading.Lock,
        compare=False,
        repr=False,
    )
    # Held while the child lives, so no process updates `node_modules` under
    # it (`_node_packages`). None in a packaged app.
    runner_presence: _node_packages.RunnerPresence | None = field(
        default=None,
        compare=False,
        repr=False,
    )


def _push_bounded(target: queue.Queue[str], line: str) -> bool:
    """Enqueue `line`, dropping the oldest entry when the queue is full.

    This replaces a plain `Queue.put`. The queue is bounded at 128 and only
    `_read_json_message` drains it -- that is, only while a request is in
    flight -- so a child that keeps writing between requests, or one discarded
    after a protocol timeout with lines still buffered in the pipe, parked this
    reader thread inside `put` for the rest of the process's life, holding its
    `Popen` and all three pipe handles with it. Every restart leaked another
    set.

    Dropping the oldest keeps the newest protocol line readable, which is the
    one a caller is waiting for; a response genuinely lost this way surfaces as
    the request timeout that already discards the child. Returns True when
    something had to be dropped.
    """
    try:
        target.put_nowait(line)
        return False
    except queue.Full:
        pass
    try:
        target.get_nowait()
    except queue.Empty:  # pragma: no cover - only the reader thread puts
        pass
    try:
        target.put_nowait(line)
    except queue.Full:  # pragma: no cover - a slot was freed a moment ago
        pass
    return True


@dataclass(frozen=True)
class _OnnxModelLayout:
    name: str
    precision: str
    allow_patterns: tuple[str, ...]
    required_files: tuple[str, ...]


def _pinned_allow_patterns(model_name: str) -> tuple[str, ...]:
    """A pinned model downloads exactly the files `PINNED_MODEL_FILES` lists,
    by name: the commit (`pinned_revision`) and the names come from the one
    table that also holds the hashes a mirror copy is checked against."""
    return tuple(PINNED_MODEL_FILES[model_name].files)


_BASE_DOWNLOAD_ALLOW_PATTERNS = (
    ".gitattributes",
    "README.md",
    "chat_template.jinja",
    "config.json",
    "generation_config.json",
    "LICENSE",
    "preprocessor_config.json",
    "processor_config.json",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
)

_Q4_DOWNLOAD_ALLOW_PATTERNS = (
    *_BASE_DOWNLOAD_ALLOW_PATTERNS,
    "onnx/*_q4.onnx",
    "onnx/*_q4.onnx_data",
    "onnx/*_q4.onnx_data_*",
)

_NEMOTRON_INT4_DOWNLOAD_ALLOW_PATTERNS = (
    ".gitattributes",
    "README.md",
    "*.json",
    "*.onnx",
    "*.onnx.data",
)

_COHERE_Q4_REQUIRED_FILES = (
    "config.json",
    "preprocessor_config.json",
    "processor_config.json",
    "tokenizer.json",
    "onnx/encoder_model_q4.onnx",
    "onnx/encoder_model_q4.onnx_data",
    "onnx/decoder_model_merged_q4.onnx",
    "onnx/decoder_model_merged_q4.onnx_data",
)

_NEMOTRON_INT4_REQUIRED_FILES = (
    "genai_config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "encoder.onnx",
    "encoder.onnx.data",
    "decoder.onnx",
    "decoder.onnx.data",
    "joint.onnx",
    "joint.onnx.data",
    "silero_vad.onnx",
)

_COHERE_Q4_LAYOUT = _OnnxModelLayout(
    name="cohere_q4",
    precision="q4",
    allow_patterns=_Q4_DOWNLOAD_ALLOW_PATTERNS,
    required_files=_COHERE_Q4_REQUIRED_FILES,
)

# Granite Speech 5.0 2B: IBM's own Transformers.js package. Three components
# (audio encoder, embedding, decoder); the embedding and the decoder are `q4f16`
# files (4-bit weights, fp16 activations) and only the audio encoder is plain
# `q4`, so the Cohere `*_q4.onnx` patterns would match the encoder alone.
_GRANITE_5_0_Q4_REQUIRED_FILES = (
    "chat_template.jinja",
    "config.json",
    "preprocessor_config.json",
    "processor_config.json",
    "tokenizer.json",
    "onnx/audio_encoder_q4.onnx",
    "onnx/audio_encoder_q4.onnx_data",
    "onnx/embed_tokens_q4f16.onnx",
    "onnx/embed_tokens_q4f16.onnx_data",
    "onnx/decoder_model_merged_q4f16.onnx",
    "onnx/decoder_model_merged_q4f16.onnx_data",
)
# IBM's own ONNX export of Granite Speech 5.0 2B. The commit is pinned like
# Fluid Speech Pro's: the repository is a month old, holds two commits, and
# `MODEL_ESTIMATED_SIZE_MB` and the measurements in `docs/models.md` describe
# this one (verified 2026-11-25 as the repository's head).
_GRANITE_5_0_Q4_LAYOUT = _OnnxModelLayout(
    name="granite_5_0_q4",
    precision="q4",
    allow_patterns=_pinned_allow_patterns("granite-speech-5.0-2b"),
    required_files=_GRANITE_5_0_Q4_REQUIRED_FILES,
)

# NeMo exports served by the pure-Python onnx-asr runtime. Both repos also ship
# fp32 graphs (2.4 GB / 3.3 GB of `.onnx.data`); the pinned names fetch only
# the int8 tier, which is what the app runs. Parakeet is pinned since
# 2026-12-08, at the head it had held since 2026-02-17: the pin is what lets a
# ModelScope copy be proven identical file by file.
_PARAKEET_INT8_LAYOUT = _OnnxModelLayout(
    name="parakeet_tdt_int8",
    precision="int8",
    allow_patterns=_pinned_allow_patterns(PARAKEET_MODEL_SIZE),
    required_files=(
        "config.json",
        "vocab.txt",
        "encoder-model.int8.onnx",
        "decoder_joint-model.int8.onnx",
    ),
)

# FluidVoice Labs' Fluid Speech Pro (Parakeet TDT 0.6B v3 post-trained,
# CC-BY-4.0), from the vendor's own ONNX repository. Besides the int8 pair
# onnx-asr loads, the repository carries fp32 copies, "clean mode" graphs and
# sherpa-onnx's separate decoder and joiner (3.6 GB in all), so the files are
# named exactly. The weights sit in `.data` files beside each graph. The commit
# is pinned because the repository is days old and its files can be replaced
# under the same name; `MODEL_ESTIMATED_SIZE_MB` and the measurements in
# `docs/models.md` describe this commit.
_FLUID_SPEECH_PRO_INT8_LAYOUT = _OnnxModelLayout(
    name="fluid_speech_pro_int8",
    precision="int8",
    allow_patterns=_pinned_allow_patterns(FLUID_SPEECH_PRO_MODEL_SIZE),
    required_files=(
        "config.json",
        "vocab.txt",
        "encoder-model.int8.onnx",
        "encoder-model.int8.onnx.data",
        "decoder_joint-model.int8.onnx",
        "decoder_joint-model.int8.onnx.data",
    ),
)

_NEMOTRON_INT4_LAYOUT = _OnnxModelLayout(
    name="nemotron_int4",
    precision="int4",
    allow_patterns=_NEMOTRON_INT4_DOWNLOAD_ALLOW_PATTERNS,
    required_files=_NEMOTRON_INT4_REQUIRED_FILES,
)

# Granite Speech 5.0 TurboCTC (multilingual). The graph is one file,
# `onnx/model_int8.onnx` (551 MB). The earlier English-only export repository
# also held `onnx/model.onnx` (1.76 GiB) and `onnx/model_fp16.onnx`, so the file
# is still named exactly rather than matched with `onnx/*.onnx`, which would
# fetch 3.2 GiB for a 552 MB model if a repository ever carried all three. The
# owner's export repository, public since 2026-11-26, is pinned like Fluid
# Speech Pro's, so the files cannot be replaced under the name.
_GRANITE_CTC_INT8_LAYOUT = _OnnxModelLayout(
    name="granite_ctc_int8",
    precision="int8",
    allow_patterns=_pinned_allow_patterns(GRANITE_CTC_MODEL_SIZE),
    required_files=(
        "config.json",
        # Read at load time and compared against the extractor's hard-coded
        # parameters, so a re-export with other ones fails instead of
        # transcribing garbage.
        "preprocessor_config.json",
        "tokenizer.json",
        "onnx/model_int8.onnx",
    ),
)

_MODEL_LAYOUTS: dict[str, _OnnxModelLayout] = {
    "cohere-transcribe-03-2026": _COHERE_Q4_LAYOUT,
    "granite-speech-5.0-2b": _GRANITE_5_0_Q4_LAYOUT,
    "nemotron-3.5-asr-streaming-0.6b-int4": _NEMOTRON_INT4_LAYOUT,
    PARAKEET_MODEL_SIZE: _PARAKEET_INT8_LAYOUT,
    FLUID_SPEECH_PRO_MODEL_SIZE: _FLUID_SPEECH_PRO_INT8_LAYOUT,
    GRANITE_CTC_MODEL_SIZE: _GRANITE_CTC_INT8_LAYOUT,
}
_REQUIRED_FILES: dict[str, tuple[str, ...]] = {
    model_name: layout.required_files for model_name, layout in _MODEL_LAYOUTS.items()
}

# How many times a CPU fallback may cost a process restart before the
# runtime accepts that this machine has no usable GPU. See
# `_should_restart_after_cpu_fallback`.
_MAX_CPU_FALLBACK_RESTARTS = 1
_ACCELERATED_DEVICES = {"webgpu", "dml", "cuda", "gpu", "webnn-gpu"}
_RUNTIME_DEVICE_LABELS = {
    "webgpu": "WebGPU",
    "dml": "DirectML GPU",
    "cuda": "CUDA GPU",
    "gpu": "GPU",
    "webnn-gpu": "WebNN GPU",
    "cpu": "CPU",
}
_DEVICE_POLICY_LABELS = {
    "auto": "Auto (WebGPU -> DirectML -> CPU)",
    "gpu": "GPU only (WebGPU -> DirectML)",
    "webgpu": "WebGPU only",
    "dml": "DirectML only",
    "cpu": "CPU only",
}
_JS_RUNTIME_READY: set[tuple[str, str]] = set()
# Orders this process's runner starts with a package update: held while
# `_ensure_js_runtime_available` checks, updates and announces a runner.
_JS_RUNTIME_LOCK = threading.Lock()
# Carries "the packages could not be updated" to the tray once per session.
# Set by the app (`main._connect_tray_notifications`), after the startup
# preload may already have raised the notice, which then waits in PENDING.
# The benchmark worker has none, and its failures are in the log only. Its
# own lock: the Qt thread sets the handler and must never wait for
# `_JS_RUNTIME_LOCK`, which an update holds for minutes.
_NODE_PACKAGES_NOTICE_LOCK = threading.Lock()
_NODE_PACKAGES_NOTICE_HANDLER: Callable[[str], None] | None = None
_NODE_PACKAGES_NOTICE_PENDING = ""
_NODE_PACKAGES_NOTICE_SENT = False
NODE_PACKAGES_NOTICE_TITLE = "Cohere/Granite packages not updated"
_NODE_PACKAGES_NOTICE_TEXT = (
    "Could not update the JavaScript packages that Cohere and Granite run "
    "on: {reason}. Both models keep working with the previous packages; "
    "the app tries again {when}."
)


def default_hf_cache_dir() -> str:
    """Return the hub cache directory `huggingface_hub` itself downloads into.

    This is the single answer to "where would a model with no Model Dir set
    be": the inventory, the download destination that progress is measured
    from, and the download slot's lock identity all ask it. It has to be the
    library's own resolution, because `snapshot_download` is called without
    `cache_dir` in that case and the library alone decides where the files go.

    `huggingface_hub` 1.8.0 (`constants.py`) resolves `HF_HUB_CACHE` first,
    then `HUGGINGFACE_HUB_CACHE`, then `HF_HOME` (which itself defaults to
    `$XDG_CACHE_HOME/huggingface`, else `~/.cache/huggingface`) plus `hub`,
    expanding `~` and `$VARIABLES`. The app used to read `HF_HOME` first and
    ignore `XDG_CACHE_HOME` entirely, so with both variables set it looked in
    `$HF_HOME/hub` while the download landed in `$HF_HUB_CACHE`: the model was
    never found where it had been written and every dictation re-entered the
    download path.

    The import is inside the function because the inventory-scan and download
    worker subprocesses import this module -- measured at +2 modules and
    0.002 s on top of this module's own import, so it is cheap, but a module
    that is imported to answer one question should not carry it.

    The library computes that constant when it is first imported, so a variable
    changed afterwards does not move it. That is the library's behaviour and
    therefore the behaviour to match: the download would not move either.
    """
    from huggingface_hub import constants  # type: ignore

    return constants.HF_HUB_CACHE


def _repo_id_for_model(model_name: str) -> str | None:
    return MODEL_REPO_MAP.get(model_name)


def pinned_revision(model_name: str) -> str | None:
    """Return the commit this model is downloaded at, or None for `main`.

    Public for `scripts/download_model.py`, whose manual workarounds (a git
    clone, a browser download) have to fetch the same commit the app does.
    """
    pinned = PINNED_MODEL_FILES.get(model_name)
    return pinned.revision if pinned is not None else None


def webgpu_download_destination(model_name: str, model_dir: str = "") -> Path | None:
    """Return the exact directory a download for this model writes into.

    Single source of truth for `download_webgpu_model_snapshot` and for download
    progress measurement. These models use a flat `local_dir` layout rather than
    the HuggingFace blob/snapshot cache, so the sibling `models--<repo>` folder
    is *not* the download target even when it exists: an unrelated full-repo copy
    left there (e.g. fp32 weights pulled by a conversion experiment) must never be
    mistaken for this download's progress.
    """
    repo_id = _repo_id_for_model(model_name)
    if repo_id is None or model_name not in _MODEL_LAYOUTS:
        return None
    base_dir = (
        Path(model_dir.strip())
        if model_dir and model_dir.strip()
        else Path(default_hf_cache_dir())
    )
    return base_dir / repo_id.rsplit("/", 1)[-1]


def _model_cache_dirs(model_name: str, model_dir: str = "") -> list[Path]:
    repo_id = _repo_id_for_model(model_name)
    if repo_id is None:
        return []

    # Both roots, the way the faster-whisper side has always searched --
    # a configured Model Dir *and* the default cache. Only one root meant a
    # model fetched by `scripts/download_model.py` (which writes to the
    # default cache) was invisible to the inventory and to the loader as soon
    # as a Model Dir was set, so the Local tab reported it as missing and the
    # preload downloaded it again. Delete already spanned both, so the app
    # would then remove the copy the scan had never listed.
    #
    # Not used by `webgpu_download_destination`, which stays the single root
    # a download writes into.
    search_dirs: list[str] = []
    if model_dir and model_dir.strip():
        search_dirs.append(model_dir.strip())
    search_dirs.append(default_hf_cache_dir())

    folder_name = f"models--{repo_id.replace('/', '--')}"
    repo_basename = repo_id.rsplit("/", 1)[-1]

    seen: set[Path] = set()
    dirs: list[Path] = []
    for base_dir in search_dirs:
        base = Path(base_dir)
        for path in (base / folder_name, base / repo_basename):
            if path in seen:
                continue
            seen.add(path)
            dirs.append(path)
    return dirs


def _is_complete_onnx_file(path: Path) -> bool:
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
            return False
        # Git LFS pointers are small text files. Leave real graph and weight
        # files unopened so inventory checks do not read model data.
        if info.st_size > 1024:
            return True
        with path.open("rb") as handle:
            prefix = handle.read(1024)
        return bool(prefix) and not prefix.strip().startswith(
            b"version https://git-lfs.github.com/spec/v1"
        )
    except OSError:
        return False


def _has_required_files(directory: Path, required_files: tuple[str, ...]) -> bool:
    if not directory.is_dir():
        return False
    return all(
        _is_complete_onnx_file(directory / relative) for relative in required_files
    )


def _valid_snapshot_path(model_name: str, cache_dir: Path) -> Path | None:
    layout = _MODEL_LAYOUTS.get(model_name)
    if layout is None:
        return None

    if _has_required_files(cache_dir, layout.required_files):
        return cache_dir

    snapshots_dir = cache_dir / "snapshots"
    if not snapshots_dir.is_dir():
        return None

    try:
        snapshots = sorted(
            (path for path in snapshots_dir.iterdir() if path.is_dir()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return None

    for snapshot in snapshots:
        if _has_required_files(snapshot, layout.required_files):
            return snapshot
    return None


def resolve_cached_webgpu_model_root(
    model_name: str, model_dir: str = ""
) -> Path | None:
    """Cache root holding a *complete* snapshot of this model, for sizing.

    Returns the root rather than the snapshot directory because a HuggingFace
    snapshot entry may be a symlink into `blobs/`, which a size sum has to skip.
    Requiring a valid snapshot is what keeps an unrelated copy of the same repo
    out of the measurement. The case that proved it: `convert_granite_nar_q4.py`
    pulled the (now retired) NAR repo's fp32 weights with `cache_dir=`, 9.4 GB
    under `models--<repo>` carrying none of the required files, and sizing that
    made the real download report 100% while it was half done.
    """
    for root in _model_cache_dirs(model_name, model_dir):
        if _valid_snapshot_path(model_name, root) is not None:
            return root
    return None


def resolve_cached_webgpu_model_path(
    model_name: str, model_dir: str = ""
) -> Path | None:
    for root in _model_cache_dirs(model_name, model_dir):
        snapshot = _valid_snapshot_path(model_name, root)
        if snapshot is not None:
            return snapshot
    return None


def find_cached_webgpu_models(model_dir: str = "") -> list[str]:
    found: set[str] = set()
    for model_name in LOCAL_ONNX_MODEL_SIZES:
        if resolve_cached_webgpu_model_path(model_name, model_dir) is not None:
            found.add(model_name)
    return [model_name for model_name in LOCAL_ONNX_MODEL_SIZES if model_name in found]


def download_webgpu_model_snapshot(
    model_name: str,
    model_dir: str = "",
    *,
    progress_hook: ProgressHook | None = None,
    mirror_hook: MirrorHook | None = None,
) -> str:
    """Fetch one local ONNX model, optionally reporting its byte counts.

    See `download_model_snapshot` for what the hooks are; without one nothing
    is measured and no bar is installed.
    """
    try:
        from huggingface_hub import snapshot_download  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "huggingface_hub is not installed. Install dependencies and try again."
        ) from exc

    repo_id = _repo_id_for_model(model_name)
    layout = _MODEL_LAYOUTS.get(model_name)
    local_dir = webgpu_download_destination(model_name, model_dir)
    if repo_id is None or layout is None or local_dir is None:
        raise ValueError(f"Unknown local ONNX model '{model_name}'.")

    # A partial left by a killed download is never read back by this version
    # of huggingface_hub and only holds the reported percentage where it left
    # off; in this layout it lives under
    # `<local_dir>/.cache/huggingface/download/`. Imported here because
    # `local_faster_whisper` imports this module at its top. No symlink probe:
    # a flat `local_dir` download creates no symlinks.
    from .local_faster_whisper import remove_orphaned_hub_partials

    remove_orphaned_hub_partials(model_name, model_dir)
    pinned = PINNED_MODEL_FILES.get(model_name)
    if pinned is not None:
        # A ModelScope publication killed midway left old files set aside;
        # put them back before any request, whichever source serves this run,
        # and ask none while one could not return (`UndoUnfinished`).
        from . import modelscope_mirror as ms

        ms.restore_before_download(local_dir, pinned.files)

    kwargs: dict[str, object] = {
        "allow_patterns": layout.allow_patterns,
        # Use a real local folder instead of the Hugging Face blob/snapshot
        # cache for these large ONNX models. The normal cache relies on
        # symlinks, which can fail on Windows without Developer Mode/admin
        # privileges (WinError 1314).
        "local_dir": str(local_dir),
        # Parallel *files*, which barely matters for these repos: every ONNX
        # model is dominated by one weight file (Parakeet 652 of 671 MB,
        # Cohere 2016 of 2128 MB), so extra workers have nothing to do.
        # Measured against the Parakeet snapshot on a ~70 Mbit/s line, two runs
        # each: 2 workers 76.7 s / 77.6 s, 8 workers 76.6 s / 76.4 s -- a 0.9 %
        # difference, i.e. noise. Kept at 2 because raising it buys nothing and
        # costs another concurrent writer per download.
        "max_workers": 2,
    }
    revision = pinned_revision(model_name)
    if revision is not None:
        kwargs["revision"] = revision
    if progress_hook is not None:
        # Files already complete in the flat destination never reach the hook:
        # huggingface_hub returns them before it builds a bar. See
        # `completed_download_bytes`. Both the scan and the bar stay behind
        # this check, so a call with no hook reads nothing off the disk.
        kwargs["tqdm_class"] = hub_progress_tqdm_class(
            offset_progress_hook(
                progress_hook, completed_download_bytes(model_name, local_dir)
            )
        )

    try:
        path = str(snapshot_download(repo_id, **kwargs))
        missing = _files_not_installed(local_dir, layout)
        if missing:
            raise HubFolderIncomplete(missing)
    except Exception as hf_error:
        # Hugging Face may be unreachable (e.g. a corporate proxy blocking the
        # whole "Generative AI and ML Applications" category). Fall back to
        # ModelScope, which serves the LFS weights from its own CDN. The flat
        # local_dir layout is identical to what snapshot_download produces, so
        # the app finds it unchanged. The mirror reports nothing, so the last
        # figure would freeze on screen for the whole transfer; retire it and
        # let the caller fall back to directory growth, which the mirror's
        # sequential writes make exact.
        report_unknown_download_progress(progress_hook)
        path = _download_onnx_via_modelscope(
            repo_id,
            local_dir,
            layout.allow_patterns,
            hf_error,
            model_name,
            mirror_hook=mirror_hook,
        )
    _verify_downloaded_layout(model_name or repo_id, repo_id, local_dir, layout)
    return path


def _verify_downloaded_layout(
    label: str,
    repo_id: str,
    local_dir: Path,
    layout: _OnnxModelLayout,
) -> None:
    """Refuse to call a download finished while required files are unusable.

    A mirror can carry a repo's metadata without its large files: ModelScope's
    copy of onnx-community/cohere-transcribe-03-2026-ONNX holds the JSON and
    the tokenizer but no ``onnx/`` directory at all. The transfer then reports
    success, the model is left unloadable, and the failure surfaces much later
    as a runtime error that says nothing about the download.
    """
    unusable = _files_not_installed(local_dir, layout)
    if not unusable:
        return
    raise RuntimeError(
        f"'{label}' downloaded incompletely: {len(unusable)} required file(s) "
        f"are missing, unreadable, empty or Git LFS pointers "
        f"({_shown_files(unusable)}). "
        f"Download the complete model for '{repo_id}' on an unrestricted "
        f"machine and point '{MODEL_FOLDER_LABEL}' at it. See {DOC_MODELS_PATH}."
    )


def _shown_files(names: list[str]) -> str:
    shown = ", ".join(names[:4])
    if len(names) > 4:
        shown = f"{shown}, and {len(names) - 4} more"
    return shown


def _files_not_installed(local_dir: Path, layout: _OnnxModelLayout) -> list[str]:
    """The required files that are missing, empty or Git LFS pointers: the
    same test the inventory applies, so a folder the Models tab lists as
    downloaded is never fetched again and one it does not list never counts
    as a finished download."""
    return [
        relative
        for relative in layout.required_files
        if not _is_complete_onnx_file(local_dir / relative)
    ]


class HubFolderIncomplete(RuntimeError):
    """huggingface_hub returned a model folder that lacks files the model needs.

    huggingface_hub 2.6.0 does that instead of raising when it cannot reach
    the Hub and the folder already holds something (a ModelScope partial, a
    snapshot `refs/main` names): `_snapshot_download.py` returns what is on
    disk whenever the file listing could not be fetched. 1.33.0 did so for a
    pinned commit only offline. Raised inside the download's `try` so the
    ModelScope fallback runs exactly as after a raised error, and worded so
    that no text claims Hugging Face was reached.
    """

    def __init__(self, missing: list[str]) -> None:
        super().__init__(
            f"huggingface_hub returned the model folder without {len(missing)} "
            f"required file(s) ({_shown_files(missing)}), as it does when it "
            "cannot reach huggingface.co"
        )


def _download_onnx_via_modelscope(
    repo_id: str,
    local_dir: Path,
    allow_patterns: tuple[str, ...],
    hf_error: Exception,
    model_name: str = "",
    *,
    mirror_hook: MirrorHook | None = None,
) -> str:
    """Fetch the model from ModelScope after Hugging Face failed.

    A pinned model (`PINNED_MODEL_FILES`) is installed from a copy only when
    every file's SHA-256, computed over the downloaded bytes, equals the
    table: a mirror serves a repository by name at whatever it holds now,
    uploaded by whoever owns that name, and the pin exists so that other
    weights under the same name are never run. Such a model may use either
    ModelScope site and tries copy after copy (`install_verified_copy`). An
    unpinned model has nothing but the host's own listing to check it by, so
    it asks modelscope.cn only (`find_repo`).
    """
    from . import modelscope_mirror as ms

    if not ms.modelscope_fallback_enabled():
        raise RuntimeError(
            f"Model download for '{repo_id}' failed: "
            f"{ms.without_full_stop(hf_error)}. {ms.SWITCHED_OFF_TEXT}"
        ) from hf_error
    pinned = PINNED_MODEL_FILES.get(model_name)
    if pinned is not None:
        return _install_pinned_from_modelscope(
            repo_id, local_dir, hf_error, model_name, pinned, mirror_hook
        )

    attempts: list[ms.CopyAttempt] = []
    copy = ms.find_repo(repo_id, attempts)
    if copy is None:
        raise RuntimeError(
            f"Model download for '{repo_id}' failed: "
            f"{ms.without_full_stop(hf_error)}. {ms.unchecked_miss_text(attempts)} "
            f"See {DOC_MODELS_PATH}."
        ) from hf_error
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
    try:
        path = ms.download_repo_to_dir(
            copy.repo_id,
            local_dir,
            allow_patterns=allow_patterns,
            endpoint=copy.endpoint,
        )
    except Exception as ms_error:
        raise RuntimeError(
            f"Model download for '{repo_id}' failed on Hugging Face ({hf_error}) "
            f"and on ModelScope {copy.host} ({copy.repo_id}: {ms_error})."
        ) from ms_error
    logger.info(
        "Downloaded %s from ModelScope %s (%s).", repo_id, copy.host, copy.repo_id
    )
    return path


def _install_pinned_from_modelscope(
    repo_id: str,
    local_dir: Path,
    hf_error: Exception,
    model_name: str,
    pinned: PinnedModelFiles,
    mirror_hook: MirrorHook | None,
) -> str:
    from . import modelscope_mirror as ms

    def announce(copy: ms.MirrorCopy) -> None:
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

    try:
        copy = ms.install_verified_copy(
            modelscope_mirror_repos(model_name),
            local_dir,
            pinned.files,
            on_copy=announce,
        )
    except ms.NoVerifiedCopy as missing:
        if (
            model_name in MODELS_WITHOUT_MODELSCOPE_MIRROR
            and missing.attempts
            and all(attempt.outcome == "missing" for attempt in missing.attempts)
        ):
            # Every host asked answered that it has no copy: what the set
            # records. The text names those hosts, not the default ones.
            from .local_faster_whisper import format_model_download_error

            raise RuntimeError(
                format_model_download_error(
                    model_name, hf_error, mirror_note=str(missing)
                )
            ) from hf_error
        found = (
            ""
            if missing.any_reached
            else " No ModelScope host could be checked for a copy."
        )
        resume = ""
        if missing.kept_partials:
            names = [f"'{name}'" for name in missing.kept_partials]
            shown = ", ".join(names[:3])
            if len(names) > 3:
                shown = f"{shown} and {len(names) - 3} more"
            resume = (
                f" What arrived of {shown} is kept, so downloading again "
                "resumes it where it stopped."
            )
        raise RuntimeError(
            f"Model download for '{repo_id}' failed: "
            f"{ms.without_full_stop(hf_error)}. On ModelScope, which must hold a "
            f"copy whose files all match commit {pinned.revision[:7]}: "
            f"{missing}.{found} Nothing was installed.{resume} See {DOC_MODELS_PATH}."
        ) from hf_error
    except ms.PublishBlocked as blocked:
        raise RuntimeError(
            f"Model download for '{repo_id}' from ModelScope did not finish: {blocked}"
        ) from blocked
    logger.info(
        "Downloaded %s from ModelScope %s (%s); the SHA-256 of all %d files "
        "equals Hugging Face commit %s.",
        model_name,
        copy.host,
        copy.repo_id,
        len(pinned.files),
        pinned.revision,
    )
    return str(local_dir)


def _default_runner_path() -> Path:
    bundled_root = getattr(sys, "_MEIPASS", "")
    if bundled_root:
        bundled = Path(str(bundled_root)) / "stt_app" / "webgpu_asr_runner.mjs"
        if bundled.is_file():
            return bundled
    return Path(__file__).resolve().parents[1] / "webgpu_asr_runner.mjs"


def _windows_executable_arch(executable: Path) -> str | None:
    """Read the PE machine field without starting the executable."""
    try:
        with executable.open("rb") as stream:
            dos_header = stream.read(64)
            if len(dos_header) != 64 or dos_header[:2] != b"MZ":
                return None
            pe_offset = int.from_bytes(dos_header[60:64], "little")
            if pe_offset < 64:
                return None
            stream.seek(pe_offset)
            pe_header = stream.read(6)
    except OSError:
        return None
    if len(pe_header) != 6 or pe_header[:4] != b"PE\x00\x00":
        return None
    return {0x8664: "x64", 0xAA64: "ARM64", 0x014C: "x86"}.get(
        int.from_bytes(pe_header[4:], "little")
    )


def _windows_x64_node_path(configured: str) -> str:
    if configured:
        path = Path(configured)
        if path.name == configured:
            path = Path(shutil.which(configured) or configured)
        candidates = [path]
    else:
        # A native ARM64 Node may be ahead of x64 Node on PATH. Windows x64
        # releases ship npm's x64 native add-ons and can only load them in
        # x64 Node, including when both processes run under emulation.
        install_roots = (
            os.environ.get("PROGRAMFILES") or r"C:\Program Files",
            os.environ.get("PROGRAMW6432", ""),
        )
        candidates = [
            Path(directory.strip('"')) / "node.exe"
            for directory in os.get_exec_path()
            if directory.strip('"')
        ]
        candidates.extend(
            Path(root) / "nodejs" / "node.exe" for root in install_roots if root
        )

    discovered_arch = None
    for candidate in dict.fromkeys(candidates):
        arch = _windows_executable_arch(candidate)
        if arch == "x64":
            # The import probe starts in the runner's folder.
            return str(candidate.absolute())
        discovered_arch = discovered_arch or arch

    detail = (
        f"Found Windows {discovered_arch} Node.js."
        if discovered_arch
        else "No compatible Node.js executable was found."
    )
    raise TranscriptionError(
        f"Cohere/Granite in this app require Windows x64 Node.js. {detail} "
        "Set STT_APP_NODE_PATH to the Windows x64 node.exe after installing "
        "Node.js 22+ for Windows x64 if needed, then restart the app."
    )


def _default_node_path(node_path: str | None = None) -> str | None:
    # Strip surrounding quotes: a value set via `setx STT_APP_NODE_PATH "..."`
    # can store the literal quotes, which then make subprocess fail with
    # WinError 2 (the quoted string is not a real file path).
    configured = (
        (node_path or os.environ.get("STT_APP_NODE_PATH", "")).strip().strip('"')
    )
    if (
        sys.platform == "win32"
        and getattr(sys, "frozen", False)
        and sysconfig.get_platform() == "win-amd64"
    ):
        return _windows_x64_node_path(configured)
    if configured:
        return configured

    for name in ("node", "node.exe"):
        resolved = shutil.which(name)
        if resolved:
            return resolved

    program_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    candidate = Path(program_files) / "nodejs" / "node.exe"
    if candidate.is_file():
        return str(candidate)
    return None


def _npm_beside_node(node_path: str | None) -> str | None:
    """Locate npm next to the resolved node executable.

    A portable Node.js install ships npm in the same directory as node. Its
    npm.cmd uses that node.exe, so it stages packages for the runner's
    architecture even when PATH leads to a different Node.js installation.
    """
    if not node_path:
        return None
    node = Path(node_path)
    if node.name == node_path:
        resolved = shutil.which(node_path)
        if resolved is None:
            return None
        node = Path(resolved)
    for name in ("npm.cmd", "npm"):
        candidate = node.parent / name
        if candidate.is_file():
            return str(candidate)
    return None


def _npm_executable(node_path: str | None) -> str | None:
    return _npm_beside_node(node_path) or shutil.which("npm") or shutil.which("npm.cmd")


def _find_source_package_root(runner: Path) -> Path | None:
    """The source checkout whose `node_modules` the runner imports, or None.

    Only a source checkout is kept in step with its lock: the nearest folder
    holding `package.json`, `package-lock.json` and `.git`, and the
    `package.json` must be this app's (`stt-app`), so a wheel installed into
    some other project's tree never runs npm there. A packaged (frozen) app
    answers None even inside a checkout -- `dist/` lies in one: its bundled
    tree never changes and must not be replaced.
    """
    if getattr(sys, "frozen", False):
        return None
    for directory in (runner.parent, *runner.parents):
        if (
            (directory / "package.json").is_file()
            and (directory / "package-lock.json").is_file()
            and (directory / ".git").exists()
        ):
            try:
                manifest = json.loads((directory / "package.json").read_text("utf-8"))
            except (OSError, ValueError):
                return None
            if isinstance(manifest, dict) and manifest.get("name") == "stt-app":
                return directory
            return None
    return None


def set_node_packages_notice_handler(handler: Callable[[str], None] | None) -> None:
    """Route the one-time "packages not updated" notice (`_check_js_runtime`).

    A notice raised before a handler existed is delivered to this one.
    """
    global _NODE_PACKAGES_NOTICE_HANDLER, _NODE_PACKAGES_NOTICE_PENDING
    with _NODE_PACKAGES_NOTICE_LOCK:
        _NODE_PACKAGES_NOTICE_HANDLER = handler
        pending = _NODE_PACKAGES_NOTICE_PENDING if handler is not None else ""
        if pending:
            _NODE_PACKAGES_NOTICE_PENDING = ""
    if pending:
        _deliver_node_packages_notice(handler, pending)


def node_packages_notice_text(reason: str, retry_after: float) -> str:
    """The tray text for an update that failed while the old tree still loads.

    `retry_after` is when npm runs again (`SyncOutcome.retry_after`, local
    time on screen), or 0 when the next start tries anyway. The reason is
    shortened so that the whole text fits the tray's limit and its second
    sentence -- the models still work, and when the next try comes -- is
    never cut off.
    """
    when = (
        f"after {datetime.fromtimestamp(retry_after, UTC).astimezone():%Y-%m-%d %H:%M}"
        if retry_after
        else "at its next start"
    )
    fixed = _NODE_PACKAGES_NOTICE_TEXT.format(reason="", when=when)
    room = TRAY_MESSAGE_MAX_CHARS - len(fixed)
    if len(reason) > room:
        reason = reason[: room - 3].rstrip() + "..."
    return _NODE_PACKAGES_NOTICE_TEXT.format(reason=reason, when=when)


def _deliver_node_packages_notice(handler: Callable[[str], None], text: str) -> None:
    try:
        handler(text)
    except Exception:
        logger.debug("node_packages_notice_failed", exc_info=True)


def _notify_previous_packages_kept(reason: str, retry_after: float) -> None:
    global _NODE_PACKAGES_NOTICE_PENDING, _NODE_PACKAGES_NOTICE_SENT
    text = node_packages_notice_text(reason, retry_after)
    with _NODE_PACKAGES_NOTICE_LOCK:
        if _NODE_PACKAGES_NOTICE_SENT:
            return
        _NODE_PACKAGES_NOTICE_SENT = True
        handler = _NODE_PACKAGES_NOTICE_HANDLER
        if handler is None:
            _NODE_PACKAGES_NOTICE_PENDING = text
            return
    _deliver_node_packages_notice(handler, text)


def _run_transformers_import_probe(
    node_path: str,
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    """Check the one package `webgpu_asr_runner.mjs` imports.

    It must stay in step with both the runner and `package.json`. The probe
    used to also import `@huggingface/tokenizers` and `onnxruntime-node`,
    which the runner stopped importing when the raw Granite graph paths were
    retired and which `package.json` never declared -- they resolve today only
    because npm hoists them out of `@huggingface/transformers`. Probing for an
    undeclared package makes the repair unreachable: the reinstall installs
    what the lock asks for, so if the hoist ever changed, the probe would
    fail, the reinstall would not fix it, and every ONNX dictation would end
    in "the runtime is not available" forever.

    `cwd` is where Node starts resolving: the runner's folder for the tree
    in use, the staging folder for an update (`_node_packages`).
    """
    return subprocess.run(
        [
            node_path,
            "--input-type=module",
            "-e",
            "await import('@huggingface/transformers')",
        ],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
        creationflags=no_window_flags(),
    )


def _probe_js_runtime(node_path: str, cwd: Path) -> tuple[bool, str]:
    """Whether Transformers.js imports from `cwd`, and the failure detail."""
    try:
        probe = _run_transformers_import_probe(node_path, cwd)
    except Exception as exc:
        return False, str(exc)
    if probe.returncode == 0:
        return True, ""
    return False, (probe.stderr or probe.stdout or "").strip()


def _check_js_runtime(
    node_path: str,
    runner: Path,
    source_root: Path | None,
    progress: Callable[[str], None],
) -> None:
    """Probe the runtime once per session; in a checkout, update it first.

    The caller holds `_JS_RUNTIME_LOCK` and, in a checkout, the package
    root's lock.
    """
    cache_key = (str(Path(node_path)), str(runner.parent))
    if cache_key in _JS_RUNTIME_READY:
        return
    outcome = _node_packages.SyncOutcome()
    if source_root is not None:
        npm_path = _npm_executable(node_path)

        def sync(*, force: bool) -> _node_packages.SyncOutcome:
            return _node_packages.sync_node_modules(
                source_root,
                npm_path=npm_path,
                probe=lambda cwd: _run_transformers_import_probe(node_path, cwd),
                progress=progress,
                force=force,
            )

        outcome = sync(force=False)
    loads, detail = _probe_js_runtime(node_path, runner.parent)
    if not loads and outcome.backed_off:
        # One more look before a failed import overrides the back-off: on a
        # loaded, slow PC the probe can time out once on a tree that works,
        # and the update it would trigger costs a full npm failure time
        # (review of 75fc685).
        loads, detail = _probe_js_runtime(node_path, runner.parent)
    if (
        not loads
        and source_root is not None
        and (not outcome.changes or outcome.backed_off)
    ):
        # npm's record says the tree is in step, yet it does not load (a
        # deleted file, an interrupted manual install), or the back-off held
        # back the update of a tree that does not load either: reinstall it
        # once, the same staged way. An update that was tried is not repeated.
        outcome = sync(force=True)
        if outcome.updated:
            loads, detail = _probe_js_runtime(node_path, runner.parent)
    if loads:
        _JS_RUNTIME_READY.add(cache_key)
        if outcome.failure:
            _notify_previous_packages_kept(outcome.failure, outcome.retry_after)
        return
    if source_root is None:
        install_hint = (
            "The JavaScript packages bundled with the app did not load; "
            "reinstalling the app restores them."
            if getattr(sys, "frozen", False)
            else "Install Node.js and run npm ci --omit=dev in the folder that "
            "holds package.json, or use the installed app, which bundles its "
            "JavaScript packages."
        )
    elif outcome.failure:
        install_hint = (
            f"The app could not install its JavaScript packages: {outcome.failure}."
        )
    elif outcome.deferred:
        install_hint = (
            "The JavaScript packages need a reinstall, which waits until no "
            "other Cohere/Granite runtime is running (a benchmark, for example)."
        )
    elif outcome.updated:
        install_hint = (
            "The app reinstalled its JavaScript packages, but the import still failed."
        )
    else:
        install_hint = (
            "package-lock.json could not be read, so the app could not reinstall "
            "its JavaScript packages."
        )
    raise TranscriptionError(
        "The ONNX JavaScript runtime is not available. "
        f"{install_hint}" + (f"\n{detail}" if detail else "")
    )


def _ensure_js_runtime_available(
    node_path: str,
    runner: Path,
    progress: Callable[[str], None] | None = None,
) -> _node_packages.RunnerPresence | None:
    """Make sure the runner can import its packages, and announce it.

    In a source checkout `node_modules` is first brought in step with
    `package-lock.json` (`_node_packages`), before the session's first
    runner start, and the returned presence must be held for as long as the
    child runs so that no process updates the tree under it; the caller
    releases it. None in a packaged app, whose bundled tree never changes.
    Runs where the runner starts -- a preload or transcription worker,
    never the Qt thread -- and waits while another process updates.
    """
    report = progress or (lambda _text: None)
    source_root = _find_source_package_root(runner)
    with _JS_RUNTIME_LOCK:
        if source_root is None:
            _check_js_runtime(node_path, runner, None, report)
            return None
        try:
            with _node_packages.package_root_lock(source_root):
                _check_js_runtime(node_path, runner, source_root, report)
                return _node_packages.hold_runner_presence()
        except TimeoutError as exc:
            raise TranscriptionError(str(exc)) from exc


class LocalOnnxWebGpuTranscriber(ProgressReporter, ITranscriber):
    """Selectable local ONNX ASR through a persistent Transformers.js process."""

    def __init__(
        self,
        model_size: str,
        language_mode: str = DEFAULT_LANGUAGE_MODE,
        device: str = "auto",
        preferred_device: str = "",
        dtype: str = "",
        offline_mode: bool = False,
        model_dir: str = "",
        node_path: str | None = None,
        runner_path: str | Path | None = None,
        startup_timeout_s: float = 180.0,
        request_timeout_s: float = 600.0,
    ) -> None:
        device = str(device or "auto").strip().lower()
        if model_size not in LOCAL_WEBGPU_MODEL_SIZES:
            raise ValueError(f"Unsupported ONNX/WebGPU model '{model_size}'.")
        if device not in LOCAL_WEBGPU_DEVICE_POLICIES:
            raise ValueError(
                "Unsupported ONNX/WebGPU device policy "
                f"'{device}'. Use one of: {', '.join(LOCAL_WEBGPU_DEVICE_POLICIES)}."
            )
        ProgressReporter.__init__(self)
        self.model_size = model_size
        # Needs self.model_size, so this must run after it is assigned above.
        self.set_language_mode(language_mode)
        self.device = device
        # The device a benchmark measured as fastest for this model. Normalized
        # here rather than trusted, so it is empty for every pinned policy (an
        # explicit choice outranks a measurement), for a device this chain
        # cannot reach, and for one that already leads it -- and then nothing
        # downstream has to ask again whether it means anything.
        self.preferred_device = effective_preferred_device(
            device, preferred_device, LOCAL_WEBGPU_AUTO_DEVICE_ORDER
        )
        self.dtype = str(dtype or LOCAL_ONNX_MODEL_PRECISION.get(model_size) or "q4")
        self.offline_mode = offline_mode
        self.model_dir = (model_dir or "").strip()
        self.node_path = node_path
        self.runner_path = Path(runner_path) if runner_path is not None else None
        self.startup_timeout_s = max(1.0, float(startup_timeout_s))
        self.request_timeout_s = max(1.0, float(request_timeout_s))

        # Serializes process lifecycle and stdin requests. ``close`` can be
        # called by another thread, so protecting writes only in
        # ``transcribe_batch`` is insufficient.
        self._lock = threading.RLock()
        self._process_state: _NodeProcessState | None = None
        self._request_id = 0
        self._runtime_device = ""
        self._gpu_available = False
        self._runtime_fallback_details: list[str] = []
        self._cpu_fallback_restarts = 0
        self.runtime_warning = ""
        # Milliseconds spent in runner starts that reached "ready" (spawn plus
        # model load), summed. The controller reads it around a transcription,
        # so a load inside it -- after a wake closed the kept runtime, or with
        # "Keep ONNX model loaded" off -- is logged as load time and not as
        # transcription time (a CPU-fallback restart adds its second start).
        self.runtime_start_ms_total = 0

    @property
    def runtime_device(self) -> str:
        return self._runtime_device

    @property
    def gpu_available(self) -> bool:
        return self._gpu_available

    @property
    def runtime_details_text(self) -> str:
        if not self._runtime_fallback_details:
            return ""
        return "Fallback attempts: " + "; ".join(self._runtime_fallback_details)

    def runtime_status_text(self) -> str:
        if not self._runtime_device:
            policy = _DEVICE_POLICY_LABELS.get(self.device, self.device)
            return f"ONNX runtime not loaded yet. Device policy: {policy}."
        label = _RUNTIME_DEVICE_LABELS.get(self._runtime_device, self._runtime_device)
        if self._runtime_device in _ACCELERATED_DEVICES:
            return f"ONNX runtime active on {label}."
        if self.device == "cpu":
            return "ONNX runtime active on CPU (selected device policy)."
        if self.preferred_device == "cpu":
            # The runtime never tried a GPU: CPU led the chain because a
            # benchmark measured it as the fastest device for this model. The
            # fallback sentence below would be a plain falsehood here.
            return (
                "ONNX runtime active on CPU (the fastest device for this model "
                "in your benchmark)."
            )
        return (
            "ONNX runtime active on CPU. WebGPU/DirectML GPU fallback was not "
            "available or did not load."
        )

    def _normalize_language_mode(self, mode: str) -> str:
        normalized = (mode or DEFAULT_LANGUAGE_MODE).strip().lower()
        supported_modes = language_modes_for_selection("local", self.model_size)
        if normalized not in supported_modes:
            normalized = DEFAULT_LANGUAGE_MODE
        return normalized

    def _language_arg(self) -> str:
        if self._language_mode != DEFAULT_LANGUAGE_MODE:
            return self._language_mode
        if self.model_size != "cohere-transcribe-03-2026":
            return ""
        # Cohere requires an explicit language. German is the safer default for
        # this app's primary user workflow when Auto reaches this provider.
        return "de"

    def _ensure_snapshot(self) -> Path:
        snapshot = resolve_cached_webgpu_model_path(self.model_size, self.model_dir)
        if snapshot is not None:
            return snapshot
        if self.offline_mode:
            raise ModelNotCachedError(
                f"ONNX/WebGPU model '{self.model_size}' is not cached locally. "
                f'Turn off "{NEVER_DOWNLOAD_LABEL}" or download it first. '
                f"See {DOC_MODELS_PATH}."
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
                f"Failed to download ONNX/WebGPU model '{self.model_size}': {exc}"
            ) from exc
        snapshot = resolve_cached_webgpu_model_path(self.model_size, self.model_dir)
        if snapshot is None:
            layout = _MODEL_LAYOUTS.get(self.model_size)
            precision = layout.precision if layout is not None else "required"
            raise TranscriptionError(
                f"Downloaded '{self.model_size}', but no complete {precision} "
                "ONNX snapshot "
                "was found."
            )
        return snapshot

    def _set_runtime_status(
        self,
        device: object,
        gpu_available: object,
        fallback_details: object = None,
    ) -> None:
        self._runtime_device = str(device or "")
        self._gpu_available = bool(gpu_available)
        if isinstance(fallback_details, list):
            self._runtime_fallback_details = [
                str(detail).strip()
                for detail in fallback_details
                if str(detail).strip()
            ]
        if self._runtime_device in _ACCELERATED_DEVICES:
            # A GPU load succeeded, so the next fallback is a fresh event and
            # gets its own retry.
            self._cpu_fallback_restarts = 0
        if self._runtime_device not in _ACCELERATED_DEVICES:
            if self.preferred_device == "cpu":
                # Not a fallback and not a warning: the benchmark said this is
                # the fastest device this model has here, so there is nothing
                # to tell the user beyond the status line.
                self.runtime_warning = ""
                return
            if self.device == "cpu":
                self.runtime_warning = (
                    "The CPU device policy is selected. This model may be much "
                    "slower than the CTranslate2 Whisper models."
                )
            else:
                self.runtime_warning = (
                    "No WebGPU or DirectML GPU runtime was selected. This model is "
                    "running on CPU and may be much slower than the CTranslate2 "
                    "Whisper models."
                )
            if self.runtime_details_text:
                self.runtime_warning = (
                    f"{self.runtime_warning} {self.runtime_details_text}"
                )
        else:
            self.runtime_warning = ""

    def _should_restart_after_cpu_fallback(self) -> bool:
        """Should the child be torn down so the GPU can be tried again?

        Only while a retry is still owed. On a machine with no usable GPU the
        `auto` policy tries `webgpu`, then `dml` on Windows, then `cpu`, so
        `fallbackErrors` carries two entries and `_runtime_device` is `cpu` --
        for every single request, forever. Without the cap that made the answer
        permanently True, and the child was killed after *each* transcription:
        `keep_onnx_model_loaded` (on by default) bought nothing on exactly the
        machines that need it most, and every dictation paid a fresh Node start
        plus a full ONNX model load. One retry still covers what this exists
        for -- a GPU that was busy or a driver that had not come back after a
        resume -- and `_set_runtime_status` re-arms it as soon as a GPU load
        succeeds.
        """
        return (
            self.device in {"auto", "gpu"}
            and self._runtime_device == "cpu"
            and bool(self._runtime_fallback_details)
            and self._cpu_fallback_restarts < _MAX_CPU_FALLBACK_RESTARTS
        )

    def _node_executable(self) -> str:
        node_path = _default_node_path(self.node_path)
        if not node_path:
            raise TranscriptionError(
                "Node.js is required for Cohere/Granite ONNX/WebGPU local models. "
                "Install Node.js 22+ or set STT_APP_NODE_PATH to node.exe."
            )
        return node_path

    def _runner_file(self) -> Path:
        runner = self.runner_path or _default_runner_path()
        if not runner.is_file():
            raise TranscriptionError(f"ONNX/WebGPU runner not found: {runner}")
        return runner

    def _start_reader_threads(self, state: _NodeProcessState) -> None:
        process = state.process

        def _read_stdout() -> None:
            if process.stdout is None:
                return
            reported = False
            for line in process.stdout:
                overflowed = _push_bounded(state.stdout_queue, line.rstrip("\r\n"))
                if overflowed and not reported:
                    reported = True
                    logger.warning(
                        "webgpu_asr_stdout_overflow dropping the oldest "
                        "lines: nothing is draining this child's output"
                    )

        def _read_stderr() -> None:
            if process.stderr is None:
                return
            for line in process.stderr:
                stripped = line.rstrip("\r\n")
                if stripped:
                    with state.stderr_lock:
                        state.stderr_lines.append(stripped)

        threading.Thread(
            target=_read_stdout,
            name="stt_app_webgpu_asr_stdout",
            daemon=True,
        ).start()
        threading.Thread(
            target=_read_stderr,
            name="stt_app_webgpu_asr_stderr",
            daemon=True,
        ).start()

    def _stderr_tail(self, state: _NodeProcessState | None = None) -> str:
        state = state or self._process_state
        if state is None:
            return ""
        # ``deque`` has no slice support; take the last 12 via list().
        with state.stderr_lock:
            return "\n".join(list(state.stderr_lines)[-12:]).strip()

    def _read_json_message(
        self,
        state: _NodeProcessState,
        deadline: float,
    ) -> dict[str, Any]:
        skipped: list[str] = []
        while True:
            # The child owns a whole Node process; without this poll Cancel
            # could not stop a running transcription, and the runtime kept a
            # core busy and its model in memory until the request finished.
            self._raise_if_canceled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                detail = self._stderr_tail(state)
                if skipped:
                    detail = (
                        f"{detail}\nNon-JSON output: {' | '.join(skipped[-3:])}".strip()
                    )
                raise _RuntimeProtocolError(
                    "Timed out waiting for ONNX/WebGPU runtime response."
                    + (f"\n{detail}" if detail else "")
                )
            try:
                line = state.stdout_queue.get(timeout=min(0.25, remaining))
            except queue.Empty:
                if state.process.poll() is not None:
                    detail = self._stderr_tail(state)
                    raise _RuntimeProtocolError(
                        "ONNX/WebGPU runtime exited unexpectedly."
                        + (f"\n{detail}" if detail else "")
                    ) from None
                continue
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                skipped.append(line)
                if len(skipped) >= _MAX_NON_JSON_MESSAGES:
                    detail = " | ".join(skipped[-3:])
                    raise _RuntimeProtocolError(
                        "ONNX/WebGPU runtime protocol was poisoned by repeated "
                        f"non-JSON output: {detail}"
                    ) from None
                continue
            if isinstance(payload, dict):
                return payload
            skipped.append(line)
            if len(skipped) >= _MAX_NON_JSON_MESSAGES:
                raise _RuntimeProtocolError(
                    "ONNX/WebGPU runtime protocol returned repeated non-object messages."
                )

    def _start_process(self) -> None:
        started_at = time.monotonic()
        node_path = self._node_executable()
        runner = self._runner_file()
        snapshot = self._ensure_snapshot()
        presence = _ensure_js_runtime_available(
            node_path, runner, progress=self._emit_progress
        )
        try:
            process = self._spawn_runner(node_path, runner, snapshot)
        except BaseException:
            if presence is not None:
                presence.release()
            raise

        state = _NodeProcessState(
            process=process,
            stdout_queue=queue.Queue(maxsize=128),
            stderr_lines=deque(maxlen=_STDERR_MAX_LINES),
            runner_presence=presence,
        )
        self._process_state = state
        self._start_reader_threads(state)

        try:
            ready = self._read_json_message(
                state,
                time.monotonic() + self.startup_timeout_s,
            )
        except Exception:
            self._discard_process_locked(state)
            raise
        if not bool(ready.get("ok")):
            detail = str(ready.get("error") or self._stderr_tail(state))
            self._discard_process_locked(state)
            raise TranscriptionError(f"ONNX/WebGPU runtime failed to load: {detail}")

        self._set_runtime_status(
            ready.get("device"),
            ready.get("gpuAvailable"),
            ready.get("fallbackErrors"),
        )
        self.runtime_start_ms_total += round((time.monotonic() - started_at) * 1000)
        self._emit_progress(self.runtime_status_text())

    def _spawn_runner(
        self, node_path: str, runner: Path, snapshot: Path
    ) -> subprocess.Popen[str]:
        policy = _DEVICE_POLICY_LABELS.get(self.device, self.device)
        measured = ""
        if self.preferred_device:
            label = _RUNTIME_DEVICE_LABELS.get(
                self.preferred_device, self.preferred_device
            )
            measured = f", {label} first (fastest in your benchmark)"
        self._emit_progress(
            f"Starting ONNX runtime for {self.model_size}: {policy}{measured}."
        )
        command = [
            node_path,
            str(runner),
            "--server",
            "--model",
            self.model_size,
            "--model-path",
            str(snapshot.absolute()),
            "--device",
            self.device,
            "--dtype",
            self.dtype,
        ]
        if self.preferred_device:
            # Only when it says something: with nothing measured the command
            # line stays byte-identical to the one every earlier build sent,
            # and an older runner that never learnt `--prefer` is never handed
            # an argument it would ignore silently.
            command += ["--prefer", self.preferred_device]
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                # Without it the installed app opened a console window for
                # node.exe on every transcription (no console of its own).
                creationflags=no_window_flags(),
            )
        except Exception as exc:
            raise TranscriptionError(
                f"Failed to start ONNX/WebGPU runtime: {exc}"
            ) from exc
        return process

    def _ensure_process(self) -> None:
        state = self._process_state
        if state is not None and state.process.poll() is None:
            return
        if state is not None:
            self._discard_process_locked(state)
        self._start_process()

    def preload_model(self) -> None:
        with self._lock:
            self._ensure_process()

    @property
    def is_model_loaded(self) -> bool:
        state = self._process_state
        return state is not None and state.process.poll() is None

    def transcribe_batch(self, audio_source: AudioInput) -> str:
        temp_path: Path | None = None
        restart_after_cpu_fallback = False
        self._raise_if_canceled()
        try:
            source_path = (
                None
                if isinstance(audio_source, bytes)
                else Path(audio_source).absolute()
            )
            if source_path is not None and is_native_riff_wav(source_path):
                audio_path = source_path
            else:
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
                    # Claim the path before writing; a failed write or decode
                    # (for example, on a full disk) still leaves a file to remove.
                    temp_path = Path(handle.name)
                    if isinstance(audio_source, bytes):
                        handle.write(audio_source)
                if source_path is not None:
                    write_normalized_wav(
                        source_path, temp_path, check_canceled=self._raise_if_canceled
                    )
                audio_path = temp_path

            self._raise_if_canceled()
            with self._lock:
                self._raise_if_canceled()
                self._ensure_process()
                state = self._process_state
                if state is None or state.process.stdin is None:
                    raise TranscriptionError("ONNX/WebGPU runtime is not available.")
                process = state.process
                self._emit_progress(f"Transcribing with {self.runtime_status_text()}")

                self._request_id += 1
                request_id = self._request_id
                request = {
                    "id": request_id,
                    "command": "transcribe",
                    "audioPath": str(audio_path),
                    "language": self._language_arg(),
                    "maxNewTokens": 1024,
                }
                try:
                    process.stdin.write(json.dumps(request) + "\n")
                    process.stdin.flush()
                except Exception as exc:
                    self._discard_process_locked(state)
                    raise TranscriptionError(
                        f"ONNX/WebGPU runtime request write failed: {exc}"
                    ) from exc

                deadline = time.monotonic() + self.request_timeout_s
                try:
                    response = self._read_json_message(state, deadline)
                    if response.get("id") != request_id:
                        raise _RuntimeProtocolError(
                            "ONNX/WebGPU runtime returned an unexpected response id "
                            f"({response.get('id')!r}, expected {request_id})."
                        )
                except (_RuntimeProtocolError, TranscriptionCanceled):
                    # The child is still working on this request and will write
                    # its response later, so the stream cannot be reused. Killing
                    # it is also what actually frees the CPU and the loaded
                    # model, which is the point of pressing Cancel.
                    self._discard_process_locked(state)
                    raise

                if not bool(response.get("ok")):
                    raise TranscriptionError(
                        "ONNX/WebGPU transcription failed: "
                        f"{response.get('error') or self._stderr_tail(state)}"
                    )
                previous_device = self._runtime_device
                self._set_runtime_status(
                    response.get("device") or self._runtime_device,
                    response.get("gpuAvailable", self._gpu_available),
                    response.get("fallbackErrors"),
                )
                if self._runtime_device != previous_device:
                    self._emit_progress(self.runtime_status_text())
                restart_after_cpu_fallback = self._should_restart_after_cpu_fallback()
                if restart_after_cpu_fallback:
                    self._emit_progress(
                        "ONNX runtime fell back to CPU; restarting before "
                        "the next request so WebGPU/DirectML can be retried."
                    )
                return str(response.get("text") or "").strip()
        except (TranscriptionError, TranscriptionCanceled):
            raise
        except Exception as exc:
            raise TranscriptionError(
                f"Local ONNX/WebGPU transcription failed: {exc}"
            ) from exc
        finally:
            if restart_after_cpu_fallback:
                self._cpu_fallback_restarts += 1
                self.close()
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def close(self) -> None:
        with self._lock:
            state = self._process_state
            if state is None:
                return
            self._process_state = None
            self._terminate_process(state, graceful=True)

    def _discard_process_locked(self, state: _NodeProcessState) -> None:
        """Kill a process whose request/response stream cannot be trusted."""
        if self._process_state is state:
            self._process_state = None
        self._terminate_process(state, graceful=False)

    @staticmethod
    def _terminate_process(state: _NodeProcessState, *, graceful: bool) -> None:
        LocalOnnxWebGpuTranscriber._end_process(state.process, graceful=graceful)
        # Only once the child is gone: a presence given back while a child
        # that refused to die still runs would let an update replace the tree
        # under it. Such a presence stays held until this process exits.
        if state.runner_presence is not None and state.process.poll() is not None:
            state.runner_presence.release()

    @staticmethod
    def _end_process(process: subprocess.Popen[str], *, graceful: bool) -> None:
        if process.poll() is not None:
            return
        if graceful:
            try:
                if process.stdin is not None:
                    process.stdin.write(json.dumps({"command": "shutdown"}) + "\n")
                    process.stdin.flush()
            except Exception:
                pass
        try:
            if graceful:
                process.wait(timeout=2.0)
            else:
                process.terminate()
                process.wait(timeout=2.0)
            return
        except Exception:
            pass
        try:
            process.kill()
            process.wait(timeout=2.0)
        except Exception:
            pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
