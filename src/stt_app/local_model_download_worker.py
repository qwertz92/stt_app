"""Subprocess entry point that downloads one local model.

It streams the downloader's own byte counters back to the parent as prefixed
JSON lines on stdout -- the same shape `benchmark_worker` uses -- so the
Settings queue and the overlay can show a real percentage and a real rate
instead of guessing them from how fast the destination directory grows. The
parent side is `local_model_download`; what the numbers mean, and why the
directory was not good enough, is in `model_download_progress`.

A worker that reports nothing leaves the display at its last reported count.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time

from .local_model_download import DOWNLOAD_ERROR_PREFIX
from .model_download_progress import (
    DOWNLOAD_EVENT_PREFIX,
    DOWNLOAD_PROGRESS_UNKNOWN,
)
from .ssl_utils import inject_system_trust_store, sync_ca_bundle_env_vars
from .transcriber.local_faster_whisper import download_model_snapshot

# hf_xet reports every 200 ms and the plain HTTP path once per 10 MiB chunk,
# so this throttle costs nothing on either and bounds a future library that
# reports per socket read.
_MIN_EVENT_INTERVAL_S = 0.2


def _emit(event: dict) -> None:
    stream = sys.stdout
    if stream is None:
        # A windowed frozen build hands a worker no stdout unless the parent
        # gave it one, and the parent may also have closed its read end.
        return
    try:
        stream.write(f"{DOWNLOAD_EVENT_PREFIX}{json.dumps(event)}\n")
        stream.flush()
    except Exception:
        # This runs inside huggingface_hub's (and hf_xet's) progress
        # callbacks. Nothing here may break the download it describes.
        pass


def _bytes_event(sample: tuple[int, int, int]) -> dict:
    done, total, transferred = sample
    return {"event": "bytes", "done": done, "total": total, "transferred": transferred}


class ProgressReporter:
    """Throttle the hook's calls into stdout events.

    Called from hf_xet's own threads as well as from the download pool, hence
    the lock. The byte count is held monotonic here as well as in the parent:
    a report that went backwards would be the one thing the parent cannot
    tell from a restart. The same holds for the network count beside it
    (`transferred`), which the parent measures the rate on.
    """

    def __init__(self, *, min_interval_s: float):
        self._min_interval_s = float(min_interval_s)
        self._lock = threading.Lock()
        self._done = 0
        self._total = 0
        self._transferred = 0
        self._emitted_at = 0.0
        self._emitted: tuple[int, int, int] | None = None
        self._pending: threading.Timer | None = None
        self._retired = False

    def report(self, done: int, total: int, transferred: int) -> None:
        now = time.monotonic()
        # Every write happens under the lock, so a sample measured before the
        # "unknown" mark can never be written after it.
        with self._lock:
            if done == DOWNLOAD_PROGRESS_UNKNOWN:
                self._retire(now)
                return
            if self._retired:
                return
            self._done = max(self._done, int(done))
            self._total = max(self._total, int(total))
            self._transferred = max(self._transferred, int(transferred))
            sample = (self._done, self._total, self._transferred)
            if sample == self._emitted:
                return
            # A changed total is published at once: it is what the percentage
            # is measured against, and it settles in the first second.
            total_changed = self._emitted is not None and sample[1] != self._emitted[1]
            if (
                self._emitted is not None
                and not total_changed
                and now - self._emitted_at < self._min_interval_s
            ):
                self._publish_when_the_interval_ends(now)
                return
            self._emitted = sample
            self._emitted_at = now
            _emit(_bytes_event(sample))

    def _retire(self, now: float) -> None:
        """Hold the lock. Hugging Face gave up; a mirror without a hook takes over.

        Nothing measured before this point may be written again: the pending
        timer is cancelled, the counts are dropped (so the final `flush` of a
        mirror download that reported nothing stays silent) and later reports
        are ignored. The parent keeps the "unknown" mark and measures the
        directory.
        """
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None
        self._retired = True
        self._done = self._total = self._transferred = 0
        self._emitted = None
        self._emitted_at = now
        _emit(
            {
                "event": "bytes",
                "done": DOWNLOAD_PROGRESS_UNKNOWN,
                "total": DOWNLOAD_PROGRESS_UNKNOWN,
            }
        )

    def _publish_when_the_interval_ends(self, now: float) -> None:
        """Hold the lock. Make sure a held-back sample is not left waiting.

        Hub updates the file bar and then the transfer bar for the same chunk,
        and a plain HTTP download makes one such pair per 10 MiB (2.6 s at
        4 MB/s). The first call is published, the second is inside the
        throttle, and no third call comes for a whole chunk: without this the
        network count reached the parent one step late.
        """
        if self._pending is not None:
            return
        delay = max(0.0, self._emitted_at + self._min_interval_s - now)
        timer = threading.Timer(delay, self.flush)
        timer.daemon = True
        self._pending = timer
        timer.start()

    def report_mirror(self, host: str) -> None:
        """Say which ModelScope host took over, for the status line."""
        _emit({"event": "mirror", "host": str(host)})

    def flush(self) -> None:
        """Publish the last sample the throttle held back."""
        with self._lock:
            if self._pending is not None:
                self._pending.cancel()
                self._pending = None
            sample = (self._done, self._total, self._transferred)
            if sample == self._emitted or not sample[0]:
                return
            self._emitted = sample
            self._emitted_at = time.monotonic()
            _emit(_bytes_event(sample))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Download one local STT model.")
    parser.add_argument("--model", required=True, help="Local model name.")
    parser.add_argument(
        "--model-dir",
        default="",
        help="Optional custom model cache directory.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    inject_system_trust_store()
    sync_ca_bundle_env_vars()
    reporter = ProgressReporter(min_interval_s=_MIN_EVENT_INTERVAL_S)
    try:
        download_model_snapshot(
            args.model,
            args.model_dir,
            progress_hook=reporter.report,
            mirror_hook=reporter.report_mirror,
        )
    except Exception as exc:
        if sys.stderr is not None:
            sys.stderr.write(f"\n{DOWNLOAD_ERROR_PREFIX}{json.dumps(str(exc))}\n")
        return 1
    reporter.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
