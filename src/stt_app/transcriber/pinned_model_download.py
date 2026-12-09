"""Verify new local model downloads before publishing them in the runtime cache."""

from __future__ import annotations

import logging
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path

from ..config import (
    APP_USER_AGENT,
    DOC_MODELS_PATH,
    DOC_SSL_PROXY_PATH,
    MODEL_REPO_MAP,
    PINNED_MODEL_FILES,
    PinnedFile,
    modelscope_mirror_repos,
)
from ..model_download_progress import MirrorHook, ProgressHook, hub_progress_tqdm_class
from ..ssl_utils import is_ssl_error
from . import modelscope_mirror as ms

logger = logging.getLogger(__name__)

PINNED_HUB_STAGING = (".cache", "stt-pinned")


def _hub_error_text(error: Exception) -> str:
    return ms.without_full_stop(error) or type(error).__name__


def _stage_hub_files(
    hub_dir: Path,
    pending: dict[str, tuple[Path, Path, PinnedFile]],
    staged: list[tuple[str, Path, Path, int]],
) -> list[str]:
    """Keep good files even after a source fails and discard wrong bytes."""
    differing = []
    for name, (target, partial, pin) in list(pending.items()):
        source = ms._contained_destination(hub_dir, name)
        if not source.is_file():
            continue
        if not ms.file_matches(source, *pin):
            source.unlink()
            differing.append(name)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, partial)
        staged.append((name, partial, target, pin.size))
        del pending[name]
    return differing


def download_pinned_snapshot(
    model_name: str,
    destination: Path,
    *,
    cleanup_root: Path | None = None,
    progress_hook: ProgressHook | None = None,
    mirror_hook: MirrorHook | None = None,
) -> str:
    """Try Hugging Face, then each ModelScope copy. Publish only verified files."""
    from .local_faster_whisper import remove_orphaned_hub_partials

    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise RuntimeError(
            "huggingface_hub is not installed. Install dependencies and try again."
        ) from exc

    repo_id = MODEL_REPO_MAP[model_name]
    pinned = PINNED_MODEL_FILES[model_name]
    remove_orphaned_hub_partials(model_name, cleanup_root or destination)
    total = pinned.total_bytes
    ms.restore_before_download(destination, pinned.files)
    hub_dir = destination.joinpath(*PINNED_HUB_STAGING)
    if hub_dir.resolve() != destination.resolve().joinpath(*PINNED_HUB_STAGING):
        raise RuntimeError(
            f"The model's Hugging Face staging folder is redirected: {hub_dir}"
        )
    targets = []
    pending = {}
    staged = []
    verified = 0
    for name, pin in pinned.files.items():
        target = ms._contained_destination(destination, name)
        partial = ms._contained_destination(destination, name + ms._PARTIAL_SUFFIX)
        targets.append(target)
        if ms.file_matches(target, *pin):
            verified += pin.size
        elif ms.file_matches(partial, *pin):
            staged.append((name, partial, target, pin.size))
        else:
            pending[name] = target, partial, pin
    _stage_hub_files(hub_dir, pending, staged)
    baseline = verified + sum(size for _, _, _, size in staged)

    peak = network = 0
    progress_lock = threading.Lock()

    def report(done: int, received: int, *, complete: bool = False) -> None:
        nonlocal peak
        if progress_hook is not None:
            peak = max(peak, min(done, total if complete else max(0, total - 1)))
            try:
                progress_hook(peak, total, received)
            except Exception:
                logger.debug("model_download_progress_hook_failed", exc_info=True)

    def report_hub(done: int, _total: int, transferred: int) -> None:
        nonlocal network
        with progress_lock:
            network = max(network, transferred)
            report(baseline + done, network)

    def report_mirror(done: int, received: int) -> None:
        nonlocal network
        network += received
        report(done, network)

    report(baseline, 0)
    hf_error: Exception | None = None
    if pending:
        kwargs: dict = {}
        if progress_hook is not None:
            kwargs["tqdm_class"] = hub_progress_tqdm_class(report_hub)
        try:
            snapshot_download(
                repo_id,
                revision=pinned.revision,
                allow_patterns=tuple(pending),
                local_dir=str(hub_dir),
                # The Hub can copy a legacy cached snapshot into local_dir
                # without hashing it. Keep retries independent of that cache.
                cache_dir=str(hub_dir / ".cache" / "hub"),
                max_workers=2,
                token=False,
                user_agent=APP_USER_AGENT,
                **kwargs,
            )
        except Exception as exc:
            hf_error = exc
        differing = _stage_hub_files(hub_dir, pending, staged)
        if differing:
            mismatch = f"Pinned size or SHA-256 mismatch for {', '.join(differing)}"
            if hf_error is not None:
                mismatch = f"{_hub_error_text(hf_error)}. {mismatch}"
            verification_error = RuntimeError(mismatch)
            verification_error.__cause__ = hf_error
            hf_error = verification_error
    if pending:
        if hf_error is None:
            hf_error = RuntimeError(
                "huggingface_hub returned the model folder without "
                f"{len(pending)} required file(s) ({', '.join(pending)})"
            )
        _download_from_mirrors(
            model_name,
            destination,
            hf_error,
            mirror_hook,
            report_mirror if progress_hook is not None else None,
        )
    else:
        ms._publish_all(staged, targets)

    shutil.rmtree(hub_dir, ignore_errors=True)
    report(total, network, complete=True)
    return str(destination)


def _download_from_mirrors(
    model_name: str,
    destination: Path,
    hf_error: Exception,
    mirror_hook: MirrorHook | None,
    on_bytes: Callable[[int, int], None] | None,
) -> None:
    repo_id = MODEL_REPO_MAP[model_name]
    pinned = PINNED_MODEL_FILES[model_name]
    failed = f"Model download for '{repo_id}' failed on Hugging Face: {_hub_error_text(hf_error)}."
    ssl_hint = (
        f" For a certificate error, see {DOC_SSL_PROXY_PATH}."
        if is_ssl_error(hf_error)
        else ""
    )
    if not ms.modelscope_fallback_enabled():
        raise RuntimeError(f"{failed} {ms.SWITCHED_OFF_TEXT}{ssl_hint}") from hf_error

    def announce(copy: ms.MirrorCopy) -> None:
        logger.warning(
            "%s Downloading from ModelScope %s (%s).", failed, copy.host, copy.repo_id
        )
        if mirror_hook is not None:
            mirror_hook(copy.host)

    try:
        copy = ms.install_verified_copy(
            modelscope_mirror_repos(model_name),
            destination,
            pinned.files,
            on_copy=announce,
            on_bytes=on_bytes,
        )
    except ms.NoVerifiedCopy as missing:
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
            f"{failed} On ModelScope, which must hold a copy whose files all match "
            f"commit {pinned.revision[:7]}: {missing}.{found} Nothing was installed."
            f"{resume} See {DOC_MODELS_PATH}.{ssl_hint}"
        ) from hf_error
    except ms.PublishBlocked as blocked:
        raise RuntimeError(
            f"{failed} Download from ModelScope did not finish: {blocked}"
        ) from blocked
    logger.info(
        "Downloaded %s from ModelScope %s (%s); all SHA-256 hashes match commit %s.",
        model_name,
        copy.host,
        copy.repo_id,
        pinned.revision,
    )
