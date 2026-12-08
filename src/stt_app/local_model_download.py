from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .model_download_coordinator import (
    ModelDownloadCanceled,
    download_shutdown_requested,
    model_download_coordinator,
)
from .model_download_progress import (
    DOWNLOAD_EVENT_PREFIX,
    DOWNLOAD_PROGRESS_UNKNOWN,
)
from .process_tree import no_window_flags

LOCAL_MODEL_DOWNLOAD_WORKER_ARG = "--local-model-download-worker"

_logger = logging.getLogger(__name__)

# Every wait on the download child is bounded. The caller is the download
# queue worker thread, and it holds the single in-process download slot --
# plus, through `file_lock`, the machine-wide one -- for as long as it is
# blocked here.
_TERMINATE_GRACE_S = 2.0
_KILL_GRACE_S = 2.0
_DRAIN_TIMEOUT_S = 5.0
# The progress reader ends with the child's stdout -- normally at the child's
# exit, but a grandchild that inherited the handle keeps the pipe open past
# it, and then the reader outlives this wait. `_close_progress_reader` says
# what happens to the stream in that case.
_READER_JOIN_TIMEOUT_S = 2.0
# How often `download_model_via_worker_process` looks at its cancel check.
_CANCEL_POLL_S = 0.1


@dataclass(frozen=True, slots=True)
class DownloadBytesSample:
    """What the worker last said about its own transfer."""

    downloaded_bytes: int
    total_bytes: int
    measured_at: float
    # Bytes that crossed the network, the count the rate is measured on; None
    # from a worker of an earlier build, which reports the file bytes only.
    transferred_bytes: int | None = None


class _ProgressState:
    """The latest byte sample of one download child.

    Written by that child's reader thread, read from the Qt thread. One lock,
    because a `DownloadBytesSample` is replaced wholesale rather than mutated.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sample: DownloadBytesSample | None = None
        self._ever_reported = False
        # The ModelScope host serving the download once Hugging Face failed;
        # "" while Hugging Face does (or nothing said otherwise).
        self._mirror_host = ""
        # One warning per download child, not one per process: a module-level
        # latch keyed by model name exempted the second download of the same
        # model in a session from ever reporting a damaged event.
        self.malformed_logged = False

    def set(self, sample: DownloadBytesSample | None) -> None:
        with self._lock:
            self._sample = sample
            if sample is not None:
                self._ever_reported = True

    def get(self) -> DownloadBytesSample | None:
        with self._lock:
            return self._sample

    @property
    def ever_reported(self) -> bool:
        with self._lock:
            return self._ever_reported

    @property
    def mirror_host(self) -> str:
        with self._lock:
            return self._mirror_host

    def set_mirror_host(self, host: str) -> None:
        with self._lock:
            self._mirror_host = host


def start_model_download_process(
    model_name: str,
    model_dir: str = "",
) -> subprocess.Popen[str]:
    env = dict(os.environ)
    env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    # The child's last stderr line is what a failed download shows as its
    # reason, and hub's once-per-process "this machine cannot create
    # symlinks" warning ends in the source line `warnings.warn(message)`.
    env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    command = model_download_command(model_name, model_dir, env)
    _clear_orphaned_partials(model_name, model_dir)
    cwd = None if getattr(sys, "frozen", False) else str(_repo_root())
    # The worker can run for minutes and third-party download libraries may
    # write enough diagnostics to fill an unread pipe. A seekable temporary
    # file keeps the polling callers non-blocking while preserving the final
    # error message for display.
    error_log = tempfile.TemporaryFile(  # noqa: SIM115 (outlives this call)
        mode="w+t", encoding="utf-8"
    )
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            text=True,
            # A pipe rather than DEVNULL, because the worker reports its own
            # byte counters on it. It is drained continuously by the reader
            # thread below -- a pipe nobody reads blocks the child once the
            # OS buffer fills, and this one is written from inside hf_xet's
            # progress callback.
            stdout=subprocess.PIPE,
            stderr=error_log,
            creationflags=no_window_flags(),
        )
    except Exception:
        error_log.close()
        raise
    process._stt_error_log = error_log  # type: ignore[attr-defined]
    # Attached with the log, because two threads reach it: the preload's own
    # worker reads the failure while the controller still points at this
    # child, so any of the Qt-thread cancel paths can release it in the same
    # moment. See `_error_log_lock`.
    process._stt_error_log_lock = threading.Lock()  # type: ignore[attr-defined]
    _attach_progress_reader(process, model_name)
    return process


def download_model_via_worker_process(
    model_name: str,
    model_dir: str = "",
    *,
    cancel_check: Callable[[], bool],
) -> None:
    """Download one model in the worker process, cancelable at any moment.

    This is the download a transcriber runs from its own load path. In the
    calling thread `snapshot_download` has no cancel hook, so a Cancel only
    reached it while it waited for the slot and then held the single worker
    thread for the whole transfer. In the worker process a cancel is a
    terminate. The caller holds the download slot, as it does for any
    download (`run_coordinated_download`).

    The cancel follows the preload path's rules. It is not honored while the
    user queued this model on the Local tab: that request waits for this
    download and joins it, and killing the transfer would restart it from
    zero. After a cancel that was honored, the killed child's partials are
    removed unless another caller waits for this model and resumes from them
    (`cleanup_incomplete_model_download`).

    Raises `ModelDownloadCanceled` when `cancel_check` or the app shutdown
    fires (on a shutdown the partials stay: the next download's orphan sweep
    clears `*.incomplete` and the mirror resumes `*.ms-part`), and
    `RuntimeError` carrying the worker's last stderr line when it fails.
    """
    coordinator = model_download_coordinator()

    def _user_canceled() -> bool:
        return cancel_check() and not coordinator.has_explicit_interest(
            model_name, model_dir
        )

    def _stop() -> bool:
        return download_shutdown_requested() or _user_canceled()

    if _stop():
        raise ModelDownloadCanceled("Model download canceled.")
    try:
        process = start_model_download_process(model_name, model_dir)
    except Exception as exc:
        raise RuntimeError(f"Failed to start model download: {exc}") from exc
    try:
        while True:
            if _stop():
                raise ModelDownloadCanceled("Model download canceled.")
            try:
                process.wait(timeout=_CANCEL_POLL_S)
                break
            except subprocess.TimeoutExpired:
                continue
    except ModelDownloadCanceled:
        terminate_model_download_process(process)
        release_model_download_process(process)
        if not download_shutdown_requested() and not coordinator.has_waiting_download(
            model_name, model_dir
        ):
            _remove_canceled_partials(model_name, model_dir)
        raise
    except BaseException:
        terminate_model_download_process(process)
        release_model_download_process(process)
        raise
    detail = model_download_process_error(process)
    if process.returncode != 0:
        raise RuntimeError(detail or f"Model download failed for '{model_name}'.")


def _remove_canceled_partials(model_name: str, model_dir: str) -> None:
    """Remove what a canceled download left; say so when something stays.

    Imported here for the reason `_clear_orphaned_partials` is: this module is
    loaded by the GUI at start-up and must not pull the transcriber package in.
    """
    from .transcriber.local_faster_whisper import cleanup_incomplete_model_download

    left = cleanup_incomplete_model_download(model_name, model_dir).left_files
    if left:
        _logger.warning(
            "model_download_canceled_partials_left model=%s files=%d",
            model_name,
            left,
        )


def _error_log_lock(process) -> threading.Lock:
    """The lock pairing a read of this child's spooled stderr with its release.

    Measured on the code before it existed, with a release landing between
    `seek(0)` and `read()`: the file was closed under the reader and the
    download's only error message came back as "". A stand-in process built
    without one has no second owner to race, so a fresh lock is the honest
    answer rather than an error.
    """
    lock = getattr(process, "_stt_error_log_lock", None)
    return lock if lock is not None else threading.Lock()


def _clear_orphaned_partials(model_name: str, model_dir: str) -> None:
    """Remove a killed download's leftovers before this one is measured.

    The child does the same thing before its own `snapshot_download`, and that
    is too late for the parent: it measures the destination directory's growth
    from the moment the child is created until the child's first byte event,
    which is a Python start-up and a metadata round trip away. An orphan seen
    in that window becomes the high-water mark, and the percentage stands
    still until the restarted transfer catches up with it -- measured at "34
    of 78 MB (approx. 43%)" for four seconds after a kill at 33.7 MB. See
    `remove_orphaned_hub_partials`, which never raises.

    Imported here rather than at the top: this module is loaded by the GUI at
    start-up and must not pull the transcriber package in with it.
    """
    from .transcriber.local_faster_whisper import remove_orphaned_hub_partials

    remove_orphaned_hub_partials(model_name, model_dir)


def _attach_progress_reader(process: subprocess.Popen[str], model_name: str) -> None:
    state = _ProgressState()
    process._stt_progress = state  # type: ignore[attr-defined]
    process._stt_progress_reader = None  # type: ignore[attr-defined]
    stream = process.stdout
    if stream is None:
        return
    reader = threading.Thread(
        target=_pump_progress,
        args=(stream, state, model_name),
        name="stt_app_model_download_progress",
        daemon=True,
    )
    try:
        reader.start()
    except (RuntimeError, MemoryError):
        # The interpreter could not create another thread. Close our read end
        # rather than leave a pipe filling up behind the child: the worker's
        # own emit swallows the resulting write error, and the caller falls
        # back to measuring the destination directory.
        _logger.warning(
            "model_download_progress_reader_unavailable model=%s", model_name
        )
        try:
            stream.close()
        except Exception:
            pass
        return
    process._stt_progress_reader = reader  # type: ignore[attr-defined]


def _pump_progress(stream, state: _ProgressState, model_name: str) -> None:
    try:
        for line in stream:
            text = str(line).strip()
            if not text.startswith(DOWNLOAD_EVENT_PREFIX):
                # Library noise on stdout, or a worker from an older build.
                continue
            sample = _sample_from_event(
                text[len(DOWNLOAD_EVENT_PREFIX) :], state, model_name
            )
            if sample is _NO_SAMPLE:
                continue
            state.set(sample)  # type: ignore[arg-type]
    except Exception:
        # A read that fails is the child going away, or our own end being
        # closed. Either way the caller falls back to directory growth.
        _logger.debug("model_download_progress_reader_stopped", exc_info=True)
    finally:
        if not state.ever_reported:
            # Names the case where an upgraded huggingface_hub stopped
            # feeding the hook: the app still works, on the old estimate.
            _logger.info("model_download_progress_absent model=%s", model_name)
        try:
            stream.close()
        except Exception:
            pass


class _NoSample:
    """Sentinel: this line carried no byte count (a damaged line, or the
    worker naming its ModelScope host), so the last sample still stands."""


_NO_SAMPLE = _NoSample()


def _is_count(value: object) -> bool:
    """A JSON integer; `true` and `false` are Python ints but not byte counts."""
    return isinstance(value, int) and not isinstance(value, bool)


def _sample_from_event(payload: str, state: _ProgressState, model_name: str):
    try:
        event = json.loads(payload)
    except ValueError:
        return _log_malformed(state, model_name, payload)
    if isinstance(event, dict) and event.get("event") == "mirror":
        host = event.get("host")
        if not isinstance(host, str) or not host.strip():
            return _log_malformed(state, model_name, payload)
        state.set_mirror_host(host.strip()[:64])
        # Not a byte count: the sample standing before it still stands.
        return _NO_SAMPLE
    if not isinstance(event, dict) or event.get("event") != "bytes":
        return _log_malformed(state, model_name, payload)
    done = event.get("done")
    total = event.get("total")
    if not _is_count(done) or not _is_count(total):
        return _log_malformed(state, model_name, payload)
    if done == DOWNLOAD_PROGRESS_UNKNOWN:
        # The worker handed the download to a path it cannot measure.
        return None
    if done < 0 or total < 0:
        return _log_malformed(state, model_name, payload)
    transferred = event.get("transferred")
    return DownloadBytesSample(
        downloaded_bytes=done,
        total_bytes=total,
        measured_at=time.monotonic(),
        # A damaged figure costs only the rate's better source, not the sample.
        transferred_bytes=(
            transferred if _is_count(transferred) and transferred >= 0 else None
        ),
    )


def _log_malformed(state: _ProgressState, model_name: str, payload: str):
    # Once per download: this runs per line, and a worker producing garbage
    # would otherwise fill the log with it. The latch is this child's own --
    # only its reader thread touches it, and the next download of the same
    # model gets its own line.
    if not state.malformed_logged:
        state.malformed_logged = True
        _logger.warning(
            "model_download_progress_event_malformed model=%s payload=%s",
            model_name,
            payload[:200],
        )
    return _NO_SAMPLE


def model_download_process_mirror_host(
    process: subprocess.Popen[str] | None,
) -> str:
    """The ModelScope host serving this download, or "" for Hugging Face."""
    state = getattr(process, "_stt_progress", None) if process is not None else None
    return state.mirror_host if state is not None else ""


def model_download_process_progress(
    process: subprocess.Popen[str] | None,
) -> DownloadBytesSample | None:
    """The worker's own byte counts, or None when it has not reported any."""
    if process is None:
        return None
    state = getattr(process, "_stt_progress", None)
    if state is None:
        return None
    return state.get()


def model_download_command(
    model_name: str,
    model_dir: str,
    env: dict[str, str],
) -> list[str]:
    worker_args = [
        "--model",
        str(model_name or "").strip(),
        "--model-dir",
        str(model_dir or "").strip(),
    ]
    if getattr(sys, "frozen", False):
        return [sys.executable, LOCAL_MODEL_DOWNLOAD_WORKER_ARG, *worker_args]

    source_root = str(_package_source_dir())
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        source_root
        if not existing_pythonpath
        else os.pathsep.join((source_root, existing_pythonpath))
    )
    return [
        sys.executable,
        "-m",
        "stt_app.local_model_download_worker",
        *worker_args,
    ]


def terminate_model_download_process(process: subprocess.Popen[str] | None) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=_TERMINATE_GRACE_S)
        return
    except Exception:
        pass
    try:
        process.kill()
    except Exception:
        pass
    try:
        # Reap it, or at least find out that we could not. Without this the
        # function returned while the child was still alive, and its callers go
        # straight on to delete the `*.incomplete` files that child may still
        # be writing. On Windows `terminate()` and `kill()` are the same
        # `TerminateProcess` call, so a child that outlived the first wait is
        # not going to fall over on the second one either -- typically one
        # wedged in an uninterruptible kernel read on the download socket.
        process.wait(timeout=_KILL_GRACE_S)
    except Exception:
        pass


def model_download_process_error(process: subprocess.Popen[str]) -> str:
    try:
        # `wait`, not `communicate`: stdout is drained by this process's own
        # progress reader thread, and `communicate` would read the same pipe
        # from a second thread of its own.
        process.wait(timeout=_DRAIN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        # A child that survived terminate and kill still owns the pipe, and an
        # unbounded wait there blocked this thread permanently: the Settings
        # cancel never completed, the download slot was never handed back, and
        # every later download in this process -- plus the benchmark worker and
        # `scripts/download_model.py`, which share the machine-wide lock --
        # waited on it until the app was restarted. Killing and waiting once
        # more is bounded for the same reason.
        try:
            process.kill()
            process.wait(timeout=_DRAIN_TIMEOUT_S)
        except Exception:
            pass
    except Exception:
        pass
    _close_progress_reader(process)
    stderr = _read_and_release_error_log(process)
    lines = [line.strip() for line in str(stderr or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _read_and_release_error_log(process) -> str:
    """Read this child's spooled stderr and close it, exactly once.

    The lock is held across the read *and* the close, so a release on another
    thread cannot land between them; both act on a spooled file and return at
    once. A log some other caller released first is gone, and reads as "".
    """
    with _error_log_lock(process):
        error_log = getattr(process, "_stt_error_log", None)
        if error_log is None:
            return ""
        try:
            error_log.flush()
            error_log.seek(0)
            return error_log.read()
        except Exception:
            return ""
        finally:
            try:
                error_log.close()
            except Exception:
                pass
            process._stt_error_log = None  # type: ignore[attr-defined]


def release_model_download_process(process: subprocess.Popen[str] | None) -> None:
    """Give back the pipe and the spooled log of a child nobody will read.

    The cancel paths terminate the child and drop it. Its reader thread, its
    stdout pipe and its stderr `TemporaryFile` outlive that drop otherwise:
    the Models tab only avoids it because its own cancel goes on to call
    `model_download_process_error`, which reaps all three as a side effect of
    reading the message. The preload's cancel reads no message and left them
    behind.

    Nothing here waits. Six of the seven call sites of
    `DictationController._terminate_preload_download_process` run on the Qt
    thread -- shutdown, a settings save, both preload restarts, the finished-
    preload slot and the cancel hotkey -- and a join there is the frozen UI
    this project keeps closing. (The seventh is the preload's own download
    worker, which is also the thread that reads the failure message: hence the
    lock below.) The reader is a daemon thread that owns its stream and closes
    it when the child's write end goes, so dropping the reference is the whole
    handover.
    """
    if process is None:
        return
    reader = getattr(process, "_stt_progress_reader", None)
    if reader is None:
        _close_download_stream(process)
    else:
        process._stt_progress_reader = None  # type: ignore[attr-defined]
    with _error_log_lock(process):
        error_log = getattr(process, "_stt_error_log", None)
        if error_log is not None:
            try:
                error_log.close()
            except Exception:
                pass
            process._stt_error_log = None  # type: ignore[attr-defined]


def _close_progress_reader(process: subprocess.Popen[str]) -> None:
    """Let the reader see EOF and go, bounded; the survivor owns the pipe.

    A reader still inside its read when the join runs out keeps the stream,
    and the caller must not touch it: on Windows, closing a pipe another
    thread is reading blocks until that read returns. Measured against a real
    child whose stdout handle a grandchild had inherited -- after terminate
    and kill of the child, `join(2.0)` returned with the reader still in
    `readline()` and `process.stdout.close()` then blocked for 16.56 s; with
    no grandchild both calls returned in 0.00 s. That close runs on the
    download queue worker thread, which holds the in-process and the
    machine-wide download slot, so an unbounded wait there is the very hang
    the bounded `wait()` beside it exists to prevent. Nothing is lost by
    leaving it: `_pump_progress` closes the stream in its own `finally`.
    """
    reader = getattr(process, "_stt_progress_reader", None)
    if reader is not None:
        try:
            reader.join(timeout=_READER_JOIN_TIMEOUT_S)
        except Exception:
            pass
        process._stt_progress_reader = None  # type: ignore[attr-defined]
        if reader.is_alive():
            _logger.warning(
                "model_download_progress_reader_still_reading timeout_s=%s",
                _READER_JOIN_TIMEOUT_S,
            )
            return
    _close_download_stream(process)


def _close_download_stream(process: subprocess.Popen[str]) -> None:
    stream = getattr(process, "stdout", None)
    if stream is None:
        return
    try:
        stream.close()
    except Exception:
        pass


def _package_source_dir() -> Path:
    return Path(__file__).resolve().parents[1]


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]
