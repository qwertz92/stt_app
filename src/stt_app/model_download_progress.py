"""Model download progress: where the bytes come from, and how they read.

Two sources feed this module.

**Reported bytes.** Where the app owns the download process
(`local_model_download_worker`, used by the Local tab's queue and by the
controller's preload) the worker installs a `tqdm_class` into
`snapshot_download` and streams huggingface_hub's own byte counters back to
the parent. Those are the real numbers: bytes fetched and bytes expected.

**Directory growth**, the fallback, for every path with no worker to ask: a
transcriber downloading from its own load path, a worker from an older build
that reports nothing, and the window between a worker starting and its first
event. `estimate_cached_model_bytes` sizes the download destination.

The fallback used to be the only source, and it is a faithful proxy only
while the downloader writes sequentially. hf_xet does not: it reconstructs a
file from chunk ranges fetched in parallel (measured on the user's own
2026-09-20 download of `granite-speech-5.0-470m-turboctc`, 552 MB in 43 s,
with the concurrency controller ramping to 60 parallel range requests), and
for a writer that seeks, `st_size` is the highest offset written, not the
bytes present. Measured with 64 MB blocks completing out of order: 36.4%
claimed with 12.1% present, then flat while the gaps behind it filled. That
is the "0%, then a jump to about 30%" the field report describes, and the
"measuring speed, briefly a wrong speed, measuring speed again" with it --
a jump divided by the window gives a rate nobody transferred, and the flat
stretch after it gave no rate at all.

Windows is *not* part of that story: a `stat()` of a file another process is
appending to tracks it exactly, measured at 1 MiB every 50 ms, buffered and
flushed alike, through `Path.stat`, `os.scandir` and the app's own
`rglob`-based sizer.

**The downloader's own count is block-wise too** (measured 2026-12-07, the real
`granite-speech-5.0-470m-turboctc-multilingual-onnx`, 553 MB at 14 MB/s,
huggingface_hub 1.33.0 with hf_xet 1.6.0, through this app's worker). The bar
this module used to read, `huggingface_hub.snapshot_download`, counts bytes
the Xet reconstruction has *written to the file in order and flushed*. Chunks
arrive from many parallel ranges, so that count read 2.5 MB for the first 12 s
of a download that had fetched 150 MB, then 113 MB, 202 MB, 317 MB and 553 MB
in single steps: 0%, 18%, 27%, 36%, 54%, 100%, with up to 14 s of standing
still between them and a "rate" between 0.0 and 27 MB/s for a line that
never left 13 MB/s (the rate was the step divided by the window). The sibling
bar `huggingface_hub.snapshot_download.transfer` counts bytes as they cross the
network, every 0.1 s, and equals the adapter's own receive counter. See
`hub_progress_tqdm_class` for how the two are combined.
"""

from __future__ import annotations

import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .config import MODEL_ESTIMATED_SIZE_MB

_DEFAULT_SPEED_WINDOW_SECONDS = 5.0
# A rate is only published once the samples it is computed from span at least
# this long. Without it one 64 MB burst arriving 0.2 s after the previous
# sample reads as 320 MB/s.
_MIN_RATE_SPAN_SECONDS = 1.0
# A reading that is stamped with the moment it changed (`reading_at`) may stay
# unchanged for a while without the line having stalled: huggingface_hub's
# plain HTTP path (a repository that is not on Xet) counts once per 10 MiB
# chunk, 2.6 s apart at 4 MB/s. The rate waits this long, or one and a half
# times the gap between the last two changes if that is longer, before an
# unchanged count starts to pull it down.
_MIN_STEP_GRACE_SECONDS = 1.0
_STEP_GRACE_FACTOR = 1.5
# The longest step gap the grace is computed from. 10 MiB at 100 KB/s, the
# slowest download whose steps should still read a rate, is 105 s apart. An
# older gap of minutes (a stall, one late chunk, then a real stop) would
# otherwise keep a rate above zero for 1.5 times its length: about 18 KB/s for
# 14 minutes after a 580 s gap.
_MAX_STEP_GAP_SECONDS = 105.0
# ETA steps, so a number the user is watching does not twitch every poll.
_ETA_MIN_SECONDS = 5.0
_ETA_STEP_SECONDS = 5

# What a progress hook is handed when the reporter stops being authoritative:
# the Hugging Face download failed and the ModelScope mirror took over, which
# has no hook of its own. Reporting nothing would have frozen the last number
# on screen for the whole mirror transfer; the parent drops the sample and
# falls back to directory growth, which for the mirror's sequential writes is
# exact.
DOWNLOAD_PROGRESS_UNKNOWN = -1

# Frames a worker progress line on the download child's stdout. It lives in
# this module rather than in the worker because the parent side needs it too,
# and importing the worker would pull the whole faster-whisper transcriber
# into the GUI process at startup.
DOWNLOAD_EVENT_PREFIX = "@@STTDL@@"

# The name huggingface_hub gives the one aggregate byte bar of a
# `snapshot_download`. Matching on the name rather than on `unit="B"` is
# load-bearing: 1.32.0 creates a *second* byte bar beside it, the transfer bar
# (`huggingface_hub.snapshot_download.transfer`, bytes actually pulled over
# the network, which Xet deduplication makes smaller than the file), and
# summing both would count most bytes twice. The reconstruct bar is the one
# that reaches the file's size, which is what a progress bar means. The name
# is identical in 1.8.0 (one byte bar) and 1.32.0 (two), and the match is
# exact so the transfer bar's dotted child name does not pass it.
HUB_SNAPSHOT_PROGRESS_BAR_NAME = "huggingface_hub.snapshot_download"
# The second byte bar of 1.32.0 and later: bytes received over the network,
# counted as each chunk arrives (the reconstruct bar above counts them once
# they are in the file, in order).
HUB_SNAPSHOT_TRANSFER_BAR_NAME = f"{HUB_SNAPSHOT_PROGRESS_BAR_NAME}.transfer"
# How much of the total the network count alone may claim. Only the
# reconstruct bar knows that every byte is in its file, and the network count
# can pass the file's size (framing, a retried range) before the last block is
# written, so it stops short of 100% and the last point is the file's.
_NETWORK_PROGRESS_CAP = 0.99

# What marks a file as still being fetched, in the two layouts the app
# downloads into: huggingface_hub's own suffix, and the ModelScope mirror's.
_PARTIAL_DOWNLOAD_SUFFIXES = (".incomplete", ".ms-part")
# huggingface_hub's bookkeeping folder inside a flat `local_dir`: metadata
# files and the partials of that layout, none of it model content.
_HUB_BOOKKEEPING_DIR = ".cache"
# The two halves of the blob cache layout. Without symlink support the second
# holds copies of files in the first -- see `completed_download_bytes`.
_BLOB_DIR = "blobs"
_SNAPSHOT_DIR = "snapshots"

# `(done, total, transferred)`: file bytes counted as progress, the file bytes
# expected, and the bytes that crossed the network (what the rate is measured
# on). `DOWNLOAD_PROGRESS_UNKNOWN` in all three retires the reporter.
ProgressHook = Callable[[int, int, int], None]
# Told the ModelScope host (`modelscope.cn`, `modelscope.ai`) once a mirror
# takes over a download Hugging Face failed, so the status line can name it.
MirrorHook = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class ModelDownloadProgress:
    model_name: str
    downloaded_bytes: int
    estimated_total_bytes: int
    speed_bytes_per_second: float | None
    display_name: str = ""
    # True when `estimated_total_bytes` is the downloader's own figure rather
    # than this app's table, which is what lets the text drop "approx.".
    total_is_reported: bool = False
    eta_seconds: float | None = None
    # True once the downloader's own figures were lost mid-download and the
    # destination had fallen behind them: Hugging Face failed and the
    # ModelScope mirror started over, so the percentage began again.
    restarted: bool = False

    @property
    def shown_name(self) -> str:
        return self.display_name or self.model_name

    @property
    def fraction(self) -> float | None:
        if self.estimated_total_bytes <= 0:
            return None
        return max(
            0.0,
            min(1.0, self.downloaded_bytes / float(self.estimated_total_bytes)),
        )

    @property
    def percent(self) -> int | None:
        fraction = self.fraction
        if fraction is None:
            return None
        # Rounding must not claim a finished download: 99.5% and a resume with
        # every file but one already on disk both round to 100.
        percent = round(fraction * 100)
        return percent if fraction >= 1.0 else min(99, percent)


class ModelDownloadSpeedTracker:
    """Turn a series of byte readings into a percentage, a rate and an ETA.

    Three properties the field report asked for, each one a rule here:

    * **The percentage never goes backwards.** A reading below the highest one
      seen for this model is clamped to it. Reported bytes only grow, but the
      fallback can dip -- a partial file renamed into place, a cleanup running
      beside the poll -- and a bar that jumps back is read as a failure.
    * **"measuring speed" is a start-up state, not a recurring one** (the one
      exception: a download served wholly from hf_xet's chunk cache counts no
      network bytes and never leaves it). A rate is
      published from the first sample pair that spans `_MIN_RATE_SPAN_SECONDS`
      *after* growth has been seen, and from then on the windowed rate is
      always published -- including 0.0 B/s for a genuine stall, which is the
      honest answer and not the same sentence as "no measurement yet".
    * **No rate is computed from one burst over a tiny interval.** The rate
      spans the whole window, oldest kept sample to newest.

    The percentage counts file bytes and the rate counts what came over the
    network (`rate_bytes`), because the two disagree by design: the file
    fills in blocks and past the network count (Xet deduplicates inside a
    file), and a rate taken from it reads 23 MB/s for a 14 MB/s line in the
    window where the file catches up. A source that has no network figure
    (directory growth, the ModelScope mirror, a worker of an older build)
    leaves `rate_bytes` out and the rate is measured on the file bytes.

    A count that moves in steps (huggingface_hub's plain HTTP path adds one
    10 MiB chunk at a time) is timed by the moment each step happened, not by
    the poll that noticed it: the caller passes `reading_at`, the time the
    reading was taken. The samples kept are the points where the count
    changed, and the rate is the slope between two of them, so 10 MiB every
    2.6 s reads 3.9 to 4.3 MB/s at every poll instead of 4.2 falling to 1.9
    between one chunk and the next (a 4 MB/s local server, 2026-12-08). A count that does not change for longer than a step lasts
    pulls the rate down as before.

    When the downloader's figures disappear and the destination is behind
    them (the Hugging Face download failed midway and the ModelScope mirror
    starts over) the high-water mark would hold the old percentage, and a rate
    of 0.0 B/s, until the mirror had passed it: 28 s in a simulation at
    10 MB/s, minutes for a 3 GB model. The tracker then
    starts again from the destination's size, forgets the rate, and says so
    (`ModelDownloadProgress.restarted`).
    """

    def __init__(self, *, window_seconds: float = _DEFAULT_SPEED_WINDOW_SECONDS):
        self._window_seconds = max(0.1, float(window_seconds))
        self._model_name = ""
        self._samples: deque[tuple[float, int]] = deque()
        self._peak_bytes = 0
        # The series the rate is measured on: the network count while the
        # source gives one, the file count (`_peak_bytes`) otherwise.
        self._rate_peak = 0
        self._rate_in_network_bytes = False
        self._rate: float | None = None
        self._saw_growth = False
        self._from_downloader = False
        self._restarted = False
        # The time between the last two changes of the count: how long a step
        # can last. Kept apart from the samples, which the window evicts.
        self._last_gap = 0.0

    def reset(
        self,
        model_name: str = "",
        downloaded_bytes: int = 0,
        *,
        from_downloader: bool = False,
        rate_bytes: int | None = None,
        reading_at: float | None = None,
        now: float | None = None,
    ) -> None:
        """Start tracking `model_name`; `rate_bytes` and `reading_at` start the
        rate series from the downloader's own figures, as `measure` does for the
        first reading of a model it has not seen."""
        self._model_name = str(model_name or "")
        self._samples.clear()
        self._peak_bytes = max(0, int(downloaded_bytes)) if self._model_name else 0
        self._rate_in_network_bytes = rate_bytes is not None
        self._rate_peak = (
            self._peak_bytes if rate_bytes is None else max(0, int(rate_bytes))
        )
        self._rate = None
        self._saw_growth = False
        self._from_downloader = bool(from_downloader)
        self._restarted = False
        self._last_gap = 0.0
        if self._model_name:
            measured_at = time.monotonic() if now is None else float(now)
            taken_at = (
                measured_at if reading_at is None else min(reading_at, measured_at)
            )
            self._samples.append((taken_at, self._rate_peak))

    def measure(
        self,
        model_name: str,
        downloaded_bytes: int,
        *,
        reported_total_bytes: int = 0,
        display_name: str = "",
        from_downloader: bool = False,
        rate_bytes: int | None = None,
        reading_at: float | None = None,
        now: float | None = None,
    ) -> ModelDownloadProgress:
        measured_at = time.monotonic() if now is None else float(now)
        reading = max(0, int(downloaded_bytes))
        network_reading = None if rate_bytes is None else max(0, int(rate_bytes))

        if model_name != self._model_name:
            self.reset(
                model_name,
                reading,
                from_downloader=from_downloader,
                rate_bytes=rate_bytes,
                reading_at=reading_at,
                now=measured_at,
            )
            return self._build(reported_total_bytes, display_name)

        # A switch between the two sources keeps the high-water mark and
        # discards the sample history. Both halves are measured. The two now
        # count the same bytes -- the reported ones carry the baseline of
        # files already complete (`completed_download_bytes`) -- so dropping
        # the peak was a visible fall: a resumed download read 100% from
        # directory growth and 0% at the worker's first event. The history is
        # dropped because the two are read at different moments by different
        # code, and the first pair spanning the switch would time a
        # difference neither of them measured. The rate itself stands until
        # the new source has produced a pair of its own, rather than falling
        # back to "measuring speed", which is the sentence the field report
        # was about. Gaining or losing the network figure starts a new series
        # the same way: it counts different bytes (the file's baseline of
        # files already complete is not in it).
        in_network_bytes = network_reading is not None
        # A reading older than the poll that brought it is timed by itself.
        stamped = reading_at is not None
        taken_at = measured_at if reading_at is None else min(reading_at, measured_at)
        if (
            bool(from_downloader) != self._from_downloader
            or in_network_bytes != self._rate_in_network_bytes
        ):
            lost_the_downloader = self._from_downloader and not from_downloader
            self._from_downloader = bool(from_downloader)
            self._rate_in_network_bytes = in_network_bytes
            if lost_the_downloader and reading < self._peak_bytes:
                self._peak_bytes = reading
                self._rate = None
                self._saw_growth = False
                self._restarted = True
            else:
                self._peak_bytes = max(self._peak_bytes, reading)
            self._rate_peak = (
                self._peak_bytes if network_reading is None else network_reading
            )
            self._samples.clear()
            self._samples.append((taken_at, self._rate_peak))
            self._last_gap = 0.0
            return self._build(reported_total_bytes, display_name)

        if reading > self._peak_bytes:
            self._peak_bytes = reading
        rate_reading = self._peak_bytes if network_reading is None else network_reading
        if rate_reading > self._rate_peak:
            self._saw_growth = True
            self._rate_peak = rate_reading
        value = self._rate_peak

        if not self._samples or value != self._samples[-1][1]:
            if self._samples:
                self._last_gap = taken_at - self._samples[-1][0]
            self._samples.append((taken_at, value))
        self._update_rate(measured_at, value, stepped=stamped)
        return self._build(reported_total_bytes, display_name)

    def _update_rate(self, measured_at: float, value: int, *, stepped: bool) -> None:
        """The slope from the newest point older than the window to the last change.

        The samples are the points where the count changed. The window is cut
        so that the first kept point is the newest one at or before it, which
        keeps a pair spanning the whole window while there is history for it.
        The pair ends at the last change; only when the count then stays put
        for longer than a step can last (`stepped` readings only, whose
        changes are timed exactly) does the interval run on towards now.
        """
        cutoff = measured_at - self._window_seconds
        while len(self._samples) > 1 and self._samples[1][0] <= cutoff:
            self._samples.popleft()
        first_at, first_bytes = self._samples[0]
        last_at = self._samples[-1][0]
        if stepped:
            gap = min(self._last_gap, _MAX_STEP_GAP_SECONDS)
            grace = max(_MIN_STEP_GRACE_SECONDS, _STEP_GRACE_FACTOR * gap)
            end_at = last_at + max(0.0, measured_at - last_at - grace)
        else:
            end_at = measured_at
        span = end_at - first_at
        if self._saw_growth and span >= _MIN_RATE_SPAN_SECONDS:
            self._rate = max(0, value - first_bytes) / span

    def _build(
        self,
        reported_total_bytes: int,
        display_name: str,
    ) -> ModelDownloadProgress:
        return measure_model_download_progress(
            self._model_name,
            self._peak_bytes,
            reported_total_bytes=reported_total_bytes,
            display_name=display_name,
            speed_bytes_per_second=self._rate,
            restarted=self._restarted,
        )


def measure_model_download_progress(
    model_name: str,
    downloaded_bytes: int,
    *,
    previous_bytes: int = 0,
    previous_at: float = 0.0,
    now: float | None = None,
    reported_total_bytes: int = 0,
    display_name: str = "",
    speed_bytes_per_second: float | None = None,
    restarted: bool = False,
) -> ModelDownloadProgress:
    """Build one progress reading.

    The total is the larger of what the downloader reported and what
    `MODEL_ESTIMATED_SIZE_MB` says. The table is the floor because the
    downloader's total is not complete at once: huggingface_hub sums it per
    file as each file's metadata arrives, so for the first moment of a
    9-file repo it is the few small files' 1.1 MB -- and with the same 1.1 MB
    already fetched that reads as 99%, which then collapses to 0.2% when the
    551 MB weight file's metadata lands. The table's figure is measured
    against the real repo (552 MB against the Hub's 552,442,697 bytes for
    `granite-speech-5.0-470m-turboctc`), so the reported total overtakes it
    without the percentage ever moving backwards.
    """
    measured_at = time.monotonic() if now is None else float(now)
    speed = speed_bytes_per_second
    if speed is None and previous_at > 0.0 and measured_at > previous_at:
        speed = max(0, int(downloaded_bytes) - int(previous_bytes)) / (
            measured_at - previous_at
        )

    estimated_mb = MODEL_ESTIMATED_SIZE_MB.get(model_name, 0)
    table_total = max(0, int(estimated_mb * 1_000_000))
    reported_total = max(0, int(reported_total_bytes))
    total = max(reported_total, table_total)
    done = max(0, int(downloaded_bytes))

    eta: float | None = None
    remaining = total - done
    if total > 0 and remaining > 0 and speed is not None and speed > 0:
        eta = remaining / speed

    return ModelDownloadProgress(
        model_name=model_name,
        downloaded_bytes=done,
        estimated_total_bytes=total,
        speed_bytes_per_second=speed,
        display_name=str(display_name or ""),
        total_is_reported=reported_total > 0 and reported_total >= table_total,
        eta_seconds=eta,
        restarted=restarted,
    )


def completed_download_bytes(model_name: str, destination: Path | None) -> int:
    """Bytes in `destination` that a resumed download will not fetch again.

    huggingface_hub returns a file that is already complete *before* it builds
    any progress bar -- `file_download.py` resolves the existing pointer or
    blob and returns it, and the `tqdm_class` is only ever reached by a file
    that really goes to the network. Those bytes therefore appear in neither
    the reported `done` nor the reported `total`, so resuming a download that
    is nearly finished read "551 of 552 MB (approx. 100%)" from directory
    growth and then "0 of 552 MB (approx. 0%)" the moment the worker's first
    event landed. Reproduced end to end with
    `granite-speech-5.0-470m-turboctc`, its 551,294,349-byte weight file
    complete and only the 1,148-byte config missing. Adding this baseline to
    both reported numbers is what makes the two sources describe the same
    thing, which is also what lets the high-water mark carry across the
    switch between them.

    Each exclusion is there for a reason:

    * A partial (`*.incomplete`, and the ModelScope mirror's `*.ms-part`) is
      not counted. Within one `snapshot_download` its bytes reach the
      percentage through the per-file bar's `initial=`, so counting them here
      would count them twice. Across processes they are not read at all --
      huggingface_hub 1.32.0 downloads to a process-unique
      `<etag>.<8 hex>.incomplete` and never resumes one, which is why
      `remove_orphaned_hub_partials` deletes them on the way into a download.
    * A symlink is not counted. The blob layout's snapshot entries point at
      blobs in the same tree and `stat()` follows them.
    * hub's bookkeeping folder is not counted: in the flat `local_dir` layout
      the ONNX models use, `<local_dir>/.cache/huggingface/download` holds
      that layout's partials and their metadata. The check is on the path
      *below* the destination, because the default cache root is itself
      `~/.cache/huggingface/hub` and matching the absolute path would exclude
      every file of every model.
    * A file under `snapshots/` whose size equals a blob's is that blob's
      *copy* and is counted once. Without the symlink privilege
      `_create_symlink(..., new_blob=False)` copies rather than links a blob
      it did not just fetch -- the state a download killed between writing
      the blob and creating its pointer leaves behind, and the one a resume
      then finds -- so both files are real: measured 3,000,000 bytes on disk
      and 6,000,000 returned. Each blob absorbs at most one snapshot file, so
      two blobs of one size beside one copy still count twice. Two unrelated
      files of exactly the same size under-count one of them, which is the
      safe direction, and nothing is hashed to tell them apart.

    The result is capped at the model's own size in `MODEL_ESTIMATED_SIZE_MB`.
    A blob cache keeps the blobs of every revision it ever fetched, so a repo
    re-uploaded upstream leaves a full model's worth of bytes that the next
    download neither fetches again nor uses; uncapped, that is a download
    starting above 100%.
    """
    if destination is None:
        return 0
    total = 0
    blob_sizes: Counter[int] = Counter()
    snapshot_sizes: list[int] = []
    try:
        if not destination.is_dir():
            return 0
        for path in destination.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            if path.name.endswith(_PARTIAL_DOWNLOAD_SUFFIXES):
                continue
            parts = path.relative_to(destination).parts
            if _HUB_BOOKKEEPING_DIR in parts:
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if parts[0] == _BLOB_DIR:
                blob_sizes[size] += 1
                total += size
            elif parts[0] == _SNAPSHOT_DIR:
                # Resolved after the walk: `rglob` does not promise to reach
                # the blob before the copy that points at it.
                snapshot_sizes.append(size)
            else:
                total += size
    except OSError:
        pass
    for size in snapshot_sizes:
        if blob_sizes[size]:
            blob_sizes[size] -= 1
            continue
        total += size
    table_total = max(0, int(MODEL_ESTIMATED_SIZE_MB.get(model_name, 0) * 1_000_000))
    return min(total, table_total) if table_total else total


def offset_progress_hook(
    hook: ProgressHook | None,
    baseline_bytes: int,
) -> ProgressHook | None:
    """Add bytes that are already on disk to everything a hook is told.

    See `completed_download_bytes` for what the baseline is and why the
    downloader does not know about it. The sentinel passes through unshifted:
    it means "stop believing me", not a byte count.
    """
    if hook is None or baseline_bytes <= 0:
        return hook
    baseline = int(baseline_bytes)

    def report(done: int, total: int, transferred: int) -> None:
        if done == DOWNLOAD_PROGRESS_UNKNOWN:
            hook(
                DOWNLOAD_PROGRESS_UNKNOWN,
                DOWNLOAD_PROGRESS_UNKNOWN,
                DOWNLOAD_PROGRESS_UNKNOWN,
            )
            return
        # Not shifted: the baseline was never fetched, so it is not throughput.
        hook(done + baseline, total + baseline, transferred)

    return report


def report_unknown_download_progress(hook: ProgressHook | None) -> None:
    """Tell a progress hook that no further reports are coming.

    Used where a download changes hands to a path with no hook of its own.
    Never raises: it sits on a download's error road.
    """
    if hook is None:
        return
    try:
        hook(
            DOWNLOAD_PROGRESS_UNKNOWN,
            DOWNLOAD_PROGRESS_UNKNOWN,
            DOWNLOAD_PROGRESS_UNKNOWN,
        )
    except Exception:
        pass


def format_transfer_rate(bytes_per_second: float) -> str:
    """Both units, because the user reads one of them off Task Manager.

    Below a megabyte per second the first one is kilobytes: "0.0 MB/s" for a
    slow tail read as a stalled download while bytes were still arriving.
    """
    mbit = f"({bytes_per_second * 8 / 1_000_000.0:.1f} Mbit/s)"
    kilobytes = round(bytes_per_second / 1_000.0)
    if kilobytes < 1_000:
        return f"{kilobytes} kB/s {mbit}"
    return f"{bytes_per_second / 1_000_000.0:.1f} MB/s {mbit}"


def format_eta(seconds: float | None) -> str:
    """Coarse remaining time, or "" when no honest one can be given.

    Rounded to five-second steps below a minute and to whole minutes above
    it: the underlying number moves with every poll, and a digit that
    twitches reads as an app that does not know.
    """
    if seconds is None or seconds < _ETA_MIN_SECONDS:
        return ""
    if seconds < 60:
        steps = int(seconds // _ETA_STEP_SECONDS) * _ETA_STEP_SECONDS
        return f"about {max(_ETA_STEP_SECONDS, steps)} s left"
    if seconds < 3600:
        minutes = int(seconds // 60) or 1
        return f"about {minutes} min left"
    return "over an hour left"


def format_model_download_progress(
    progress: ModelDownloadProgress,
    *,
    queued_count: int = 0,
    include_progress_bar: bool = False,
    mirror_host: str = "",
) -> str:
    downloaded_mb = progress.downloaded_bytes / 1_000_000.0
    if progress.estimated_total_bytes > 0:
        total_mb = progress.estimated_total_bytes / 1_000_000.0
        progress_bar = ""
        if include_progress_bar and progress.fraction is not None:
            width = 18
            filled = round(progress.fraction * width)
            progress_bar = f" [{'#' * filled}{'.' * (width - filled)}]"
        # "approx." only while the total is this app's own table figure. With
        # the downloader's number there is nothing approximate about it.
        qualifier = "" if progress.total_is_reported else "approx. "
        detail = (
            f"Downloading {progress.shown_name}:{progress_bar} "
            f"{downloaded_mb:.0f} of {total_mb:.0f} MB "
            f"({qualifier}{progress.percent}%)"
        )
    else:
        detail = f"Downloading {progress.shown_name}: {downloaded_mb:.0f} MB cached"

    if progress.speed_bytes_per_second is None:
        detail = f"{detail}, measuring speed"
    else:
        detail = f"{detail}, {format_transfer_rate(progress.speed_bytes_per_second)}"

    eta = format_eta(progress.eta_seconds)
    if eta:
        detail = f"{detail}, {eta}"

    if mirror_host:
        # The download worker said which ModelScope site serves the files.
        detail = f"{detail}. Hugging Face failed, downloading from {mirror_host}"
    elif progress.restarted:
        # The percentage began again; a bar that falls says why.
        detail = f"{detail}. Hugging Face failed, retrying from the ModelScope mirror"
    if queued_count > 0:
        suffix = "model" if queued_count == 1 else "models"
        detail = f"{detail}. {queued_count} {suffix} queued"
    return f"{detail}."


def format_download_queue_line(queued_labels: list[str]) -> str:
    """What the download queue will start next, by on-screen name.

    A row reading "Queued, 2 of 3" says where a model is in the line; it does
    not say what the line is while the user is watching the progress area.
    """
    if not queued_labels:
        return ""
    head = queued_labels[0]
    extra = len(queued_labels) - 1
    if extra <= 0:
        return f"Next: {head}"
    return f"Next: {head} (+{extra} more)"


class _ByteBars:
    """What the two byte bars of one snapshot download have counted.

    Shared by every bar the `tqdm_class` builds, because one number is made
    from both: the file bytes the reconstruct bar has counted, the bytes the
    transfer bar has counted, and the total only the reconstruct bar carries.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reconstructed = 0.0
        self._network = 0.0
        self._total = 0
        # The transfer bar exists from huggingface_hub 1.32.0 on.
        self._has_network_bar = False

    def has_network_bar(self) -> None:
        with self._lock:
            self._has_network_bar = True

    def add(self, network: bool, size: float) -> None:
        with self._lock:
            if network:
                self._network += size
            else:
                self._reconstructed += size

    def reading(self, total: int | None = None) -> tuple[int, int, int]:
        """`(done, total, transferred)` as `ProgressHook` takes them."""
        with self._lock:
            if total is not None:
                self._total = max(self._total, total)
            reconstructed = int(self._reconstructed)
            network = int(self._network)
            total = self._total
            has_network_bar = self._has_network_bar
        # The network count leads the file's: the file is written in order
        # and in blocks, and ends above the network count when Xet
        # deduplicated inside it. The file count alone says a block has been
        # written; the network count says bytes are arriving.
        network_progress = (
            network if total <= 0 else min(network, int(total * _NETWORK_PROGRESS_CAP))
        )
        done = max(reconstructed, network_progress)
        # Bytes served from hf_xet's local chunk cache enter the file count and
        # never the network count: the rate is measured on the network alone.
        # Only a hub without a transfer bar (before 1.32.0) has no network
        # count, and its file count is then the best throughput there is.
        return done, total, network if has_network_bar else reconstructed


def hub_progress_tqdm_class(report: ProgressHook | None):
    """A `tqdm_class` for `snapshot_download` that reports real byte counts.

    `tqdm_class` is the only public seam huggingface_hub offers into its own
    accounting, and it is stable across the versions this app runs on: the
    class is instantiated for every progress bar the download creates. Two of
    them count bytes, and both are read (see the module docstring for the
    measurement behind this):

    * `HUB_SNAPSHOT_PROGRESS_BAR_NAME`, the aggregate over every file: bytes
      the Xet reconstruction has written to the file in order. It carries the
      total, and it is the only count that says the download is complete. It
      moves in blocks of tens of megabytes.
    * `HUB_SNAPSHOT_TRANSFER_BAR_NAME` (1.32.0 and later): bytes received from
      the network, counted as each chunk arrives. Xet deduplication makes its
      end lower than the file's size (505 of 553 MB measured), so alone it
      would stop short of 100%.

    The hook is told `(done, total, transferred)`: `done` is the larger of
    the two counts (the network's held below the last point, so only the
    file's count can say 100%), `transferred` is the network count, which the
    rate is measured on. Adding the two counts together would count most
    bytes twice, which is why this once matched one bar's name only.

    Bars this function does not recognise -- the files-count bar of the thread
    pool, anything a later version adds -- are constructed and then ignored,
    which leaves the caller with no samples and the parent on directory growth
    rather than on a wrong number.

    Three details that are not obvious:

    * The subclass is of `huggingface_hub.utils.tqdm`, not of `tqdm` itself.
      That base absorbs the `name=` keyword real tqdm has no idea about, and
      carries the `__delattr__` and lock class methods the thread-pool helper
      needs.
    * The app runs the worker with `HF_HUB_DISABLE_PROGRESS_BARS=1`, so tqdm
      itself is disabled and `tqdm.update` returns before touching `self.n`.
      The counts kept here are therefore our own, never read back off tqdm.
    * `update` is called from hf_xet's own threads as well as from the
      download pool, so the counts are taken under a lock, and nothing raised
      here may reach the downloader.
    """
    if report is None:
        return None

    # Lazy: this module is imported by the GUI process, which must not pull in
    # huggingface_hub and tqdm to render a percentage.
    from huggingface_hub.utils import tqdm as hf_tqdm  # type: ignore

    bars = _ByteBars()

    class _ReportingTqdm(hf_tqdm):  # type: ignore[misc, valid-type]
        def __init__(self, *args, **kwargs):
            name = kwargs.get("name")
            self._stt_is_file_bar = name == HUB_SNAPSHOT_PROGRESS_BAR_NAME
            self._stt_is_network_bar = name == HUB_SNAPSHOT_TRANSFER_BAR_NAME
            self._stt_reports = self._stt_is_file_bar or self._stt_is_network_bar
            if self._stt_is_network_bar:
                bars.has_network_bar()
            self._stt_count(float(kwargs.get("initial") or 0))
            super().__init__(*args, **kwargs)
            self._stt_emit()

        def update(self, n=1):
            self._stt_count(float(n or 0))
            self._stt_emit()
            return super().update(n)

        def refresh(self, *args, **kwargs):
            # The per-file bars add their expected size to this bar's `total`
            # and then refresh it, which is how the total becomes known.
            self._stt_emit()
            return super().refresh(*args, **kwargs)

        def _stt_count(self, size: float) -> None:
            if self._stt_reports and size:
                bars.add(self._stt_is_network_bar, size)

        def _stt_emit(self) -> None:
            if not getattr(self, "_stt_reports", False):
                return
            try:
                # The total is the reconstruct bar's: the transfer bar's own
                # is snapped to what was received when the download ends.
                total = (
                    int(getattr(self, "total", 0) or 0)
                    if self._stt_is_file_bar
                    else None
                )
                report(*bars.reading(total))
            except Exception:
                # A progress report may not break the download it describes.
                pass

    return _ReportingTqdm
