import itertools
from pathlib import Path

import pytest

from stt_app.config import MODEL_ESTIMATED_SIZE_MB
from stt_app.model_download_progress import (
    DOWNLOAD_PROGRESS_UNKNOWN,
    HUB_SNAPSHOT_PROGRESS_BAR_NAME,
    ModelDownloadSpeedTracker,
    completed_download_bytes,
    format_download_queue_line,
    format_eta,
    format_model_download_progress,
    format_transfer_rate,
    hub_progress_tqdm_class,
    measure_model_download_progress,
    offset_progress_hook,
    report_unknown_download_progress,
)

# The table figure a reported total has to beat, pinned for `large-v3` so the
# arithmetic below does not follow edits to MODEL_ESTIMATED_SIZE_MB (it was
# Whisper `small`'s real 486 MB until that model was retired).
_TABLE_MB = 486
_TABLE_BYTES = _TABLE_MB * 1_000_000


@pytest.fixture(autouse=True)
def _pinned_table_figure(monkeypatch):
    monkeypatch.setitem(MODEL_ESTIMATED_SIZE_MB, "large-v3", _TABLE_MB)


def test_measure_model_download_progress_calculates_percent_and_speed():
    progress = measure_model_download_progress(
        "large-v3",
        242_000_000,
        previous_bytes=142_000_000,
        previous_at=10.0,
        now=12.0,
    )

    assert progress.percent == 50
    assert progress.speed_bytes_per_second == 50_000_000


def test_measure_model_download_progress_clamps_estimated_percent():
    progress = measure_model_download_progress(
        "large-v3",
        700_000_000,
    )

    assert progress.percent == 100


def test_a_reported_total_replaces_the_table_and_drops_approx():
    """The downloader's own figure is not an estimate, and the text says so."""
    reported = measure_model_download_progress(
        "large-v3",
        100_000_000,
        reported_total_bytes=500_000_000,
    )
    estimated = measure_model_download_progress("large-v3", 100_000_000)

    assert reported.estimated_total_bytes == 500_000_000
    assert reported.total_is_reported is True
    assert "approx." not in format_model_download_progress(reported)
    assert estimated.estimated_total_bytes == _TABLE_BYTES
    assert estimated.total_is_reported is False
    assert "approx." in format_model_download_progress(estimated)


def test_the_table_is_the_floor_while_the_reported_total_is_still_growing():
    """huggingface_hub sums its total per file as each file's metadata lands.

    For the first moment of a multi-file repo that total is the few small
    files -- and with the same small files already fetched it reads as 99%,
    then collapses when the weight file's metadata arrives.
    """
    early = measure_model_download_progress(
        "large-v3",
        1_100_000,
        reported_total_bytes=1_148_000,
    )

    assert early.estimated_total_bytes == _TABLE_BYTES
    assert early.percent == 0
    assert early.total_is_reported is False


def test_the_percentage_never_goes_backwards_within_one_download():
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("large-v3", 0, now=10.0)

    high = tracker.measure("large-v3", 240_000_000, now=11.0)
    dipped = tracker.measure("large-v3", 120_000_000, now=12.0)

    assert high.percent == 49
    assert dipped.percent == 49
    assert dipped.downloaded_bytes == 240_000_000


def test_the_rate_follows_the_network_bytes_when_the_file_jumps():
    """The rate is what crossed the network, not how fast the file filled.

    A download at 14 MB/s whose file catches up by 48 MB in the last poll (the
    deduplicated bytes of a Xet file appearing at once) must keep reading
    14 MB/s; counted in file bytes that last window said 23 MB/s.
    """
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("large-v3", 0, from_downloader=True, now=0.0)
    network = 0
    for step in range(1, 30):
        network += 7_000_000
        done = network + (48_000_000 if step == 29 else 0)
        progress = tracker.measure(
            "large-v3",
            done,
            reported_total_bytes=_TABLE_BYTES + 100_000_000,
            from_downloader=True,
            rate_bytes=network,
            now=step * 0.5,
        )
        if step >= 3:
            assert progress.speed_bytes_per_second == pytest.approx(
                14_000_000, rel=0.15
            ), step


def test_a_rate_with_no_network_figure_is_measured_from_the_file_bytes():
    """Directory growth and the ModelScope mirror report one count only."""
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("large-v3", 0, now=0.0)

    tracker.measure("large-v3", 10_000_000, now=1.0)
    progress = tracker.measure("large-v3", 20_000_000, now=2.0)

    assert progress.speed_bytes_per_second == pytest.approx(10_000_000)


def test_a_stalled_network_reads_zero_even_while_the_file_still_fills():
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("large-v3", 0, from_downloader=True, now=0.0)
    for at, network in ((1.0, 50_000_000), (2.0, 60_000_000)):
        tracker.measure(
            "large-v3", network, from_downloader=True, rate_bytes=network, now=at
        )

    progress = tracker.measure(
        "large-v3",
        80_000_000,
        from_downloader=True,
        rate_bytes=60_000_000,
        now=8.0,
    )

    assert progress.speed_bytes_per_second == 0.0


def test_the_mirror_takes_over_from_the_network_count_with_its_own_figures():
    """Hugging Face failed, the ModelScope mirror has no hook, and the worker
    retires its sample (`DOWNLOAD_PROGRESS_UNKNOWN`). The caller measures the
    directory again, in file bytes: the mirror writes sequentially, so that is
    exact. The percentage starts again from the directory's size (holding the
    old figure left the bar standing still while bytes arrived), and the rate
    is the directory's own growth, not a difference between the two series."""
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("large-v3", 0, from_downloader=True, now=0.0)
    tracker.measure(
        "large-v3", 100_000_000, from_downloader=True, rate_bytes=90_000_000, now=1.0
    )

    after_switch = tracker.measure("large-v3", 40_000_000, now=2.0)
    growing = tracker.measure("large-v3", 130_000_000, now=3.0)
    later = tracker.measure("large-v3", 160_000_000, now=4.0)

    assert after_switch.downloaded_bytes == 40_000_000
    assert after_switch.restarted
    assert growing.downloaded_bytes == 130_000_000
    assert later.speed_bytes_per_second == pytest.approx(60_000_000)


_CHUNK = 10 * 1024 * 1024  # huggingface_hub.constants.DOWNLOAD_CHUNK_SIZE


def _stepped_polls(
    *,
    until: float,
    stop_after: float | None = None,
    bytes_per_second: float = 4_000_000,
):
    """A plain HTTP download as the Models tab reads it.

    The count grows by one 10 MiB chunk at a time (2.62 s apart at 4 MB/s) and
    the tab polls every 0.5 s; each reading carries the moment its chunk
    completed.
    """
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("large-v3", 0, from_downloader=True, now=0.0)
    step_s = _CHUNK / bytes_per_second
    polls = []
    for index in range(1, int(until / 0.5) + 1):
        now = index * 0.5
        steps = int(now // step_s)
        if stop_after is not None:
            steps = min(steps, int(stop_after // step_s))
        count = steps * _CHUNK
        progress = tracker.measure(
            "large-v3",
            count,
            reported_total_bytes=_TABLE_BYTES,
            from_downloader=True,
            rate_bytes=count,
            reading_at=min(now, steps * step_s) if steps else None,
            now=now,
        )
        polls.append((now, progress.speed_bytes_per_second))
    return polls


def test_a_count_that_moves_in_chunks_reads_the_rate_of_the_line():
    """huggingface_hub's plain HTTP path adds a 10 MiB chunk at a time.

    Timed by the poll that noticed it, 4 MB/s read 4.2 right after a chunk and
    1.9 just before the next one (a 4 MB/s local server, 2026-12-07).
    Timed by the moment the chunk completed it reads 4 MB/s at every poll.
    """
    polls = _stepped_polls(until=40.0)

    settled = [rate for now, rate in polls if now >= 8.0]
    assert settled
    assert all(rate == pytest.approx(4_000_000, rel=0.06) for rate in settled)


def test_a_step_longer_than_the_window_keeps_the_rate_between_steps():
    """10 MiB every 6.0 s (1.75 MB/s) is a step longer than the 5 s window:
    the window dropped the older point and the last gap with it, the grace
    shrank to 1 s and the rate read 0.0 B/s for the last second of every step
    although the next chunk was not yet late (reviewer's finding, 2026-12-08)."""
    polls = _stepped_polls(until=60.0, bytes_per_second=_CHUNK / 6.0)

    settled = [rate for now, rate in polls if now >= 13.0]
    assert settled
    assert all(rate == pytest.approx(_CHUNK / 6.0, rel=0.06) for rate in settled)


def test_a_gap_of_minutes_does_not_keep_a_rate_alive_for_a_quarter_of_an_hour():
    """4 MB/s for 20 s, nothing until 600 s, one chunk at 600 s, then a real
    stop. The 580 s gap must not give 1.5 times its length as grace: the rate
    would have stayed above zero until about 1,470 s (reviewer's series)."""
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("large-v3", 0, from_downloader=True, now=0.0)
    step_s = _CHUNK / 4_000_000
    early_steps = int(20.0 // step_s)
    rates = {}
    for index in range(1, 3001):
        now = index * 0.5
        if now <= 20.0:
            steps = int(now // step_s)
            changed_at = steps * step_s
        elif now < 600.0:
            steps = early_steps
            changed_at = steps * step_s
        else:
            steps = early_steps + 1
            changed_at = 600.0
        count = steps * _CHUNK
        progress = tracker.measure(
            "large-v3",
            count,
            reported_total_bytes=_TABLE_BYTES,
            from_downloader=True,
            rate_bytes=count,
            reading_at=changed_at if steps else None,
            now=now,
        )
        rates[now] = progress.speed_bytes_per_second

    assert rates[600.0] > 0
    assert rates[1000.0] == 0.0
    assert rates[1500.0] == 0.0


def test_a_chunked_count_that_stops_still_pulls_the_rate_down():
    polls = _stepped_polls(until=40.0, stop_after=20.0)

    rates = dict(polls)
    assert rates[20.0] == pytest.approx(4_000_000, rel=0.06)
    assert rates[40.0] == 0.0
    # No sudden fall at the end of the grace: the rate only declines.
    after_stop = [rate for now, rate in polls if now >= 20.0]
    assert all(
        later <= earlier * (1 + 1e-9)
        for earlier, later in itertools.pairwise(after_stop)
    )


def test_a_series_that_starts_at_a_source_switch_begins_when_its_count_changed():
    """The count was already 100 MB when the poll at 10.0 s noticed it, and
    had changed at 8.0 s. Starting the series at the poll doubled the first
    rate (10 MB in 2 s instead of in 4 s: 5.0 against 2.5 MB/s)."""
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("small", 0, from_downloader=False, now=0.0)
    tracker.measure(
        "small",
        100_000_000,
        from_downloader=True,
        rate_bytes=100_000_000,
        reading_at=8.0,
        now=10.0,
    )

    later = tracker.measure(
        "small",
        110_000_000,
        from_downloader=True,
        rate_bytes=110_000_000,
        reading_at=12.0,
        now=12.5,
    )

    assert later.speed_bytes_per_second == pytest.approx(2_500_000)


def test_the_first_reading_of_a_model_starts_the_series_like_a_switch_does():
    """A tracker that sees a model for the first time with the downloader's
    figures (`rate_bytes`, `reading_at`) must start its series from them. It
    started from the poll's time and without the network flag, so the second
    call looked like a source switch, dropped the first reading and showed
    "measuring speed" once more (final review, 2026-12-08)."""
    tracker = ModelDownloadSpeedTracker()
    tracker.measure(
        "small",
        10_000_000,
        from_downloader=True,
        rate_bytes=10_000_000,
        reading_at=8.0,
        now=10.0,
    )

    second = tracker.measure(
        "small",
        20_000_000,
        from_downloader=True,
        rate_bytes=20_000_000,
        reading_at=12.0,
        now=12.0,
    )

    assert second.speed_bytes_per_second == pytest.approx(2_500_000)


def test_the_percentage_restarts_when_the_mirror_starts_over():
    """Hugging Face failed at 51% and the ModelScope mirror starts again from
    the destination's size. The old rule held 51% and a rate of 0.0 B/s until
    the mirror passed it (28 s in this simulation, minutes for a 3 GB model); a bar that stands still while bytes arrive is read as
    a hang."""
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("large-v3", 0, from_downloader=True, now=0.0)
    for step in range(1, 41):
        network = 14_000_000 * step // 2
        tracker.measure(
            "large-v3",
            network,
            reported_total_bytes=_TABLE_BYTES,
            from_downloader=True,
            rate_bytes=network,
            now=step * 0.5,
        )

    at_switch = tracker.measure("large-v3", 2_000_000, now=20.5)
    assert at_switch.percent == 0
    assert at_switch.restarted is True
    assert at_switch.speed_bytes_per_second is None
    assert "retrying from the ModelScope mirror" in format_model_download_progress(
        at_switch
    )

    for step in range(1, 9):
        progress = tracker.measure(
            "large-v3", 2_000_000 + 5_000_000 * step, now=20.5 + step
        )
    assert progress.percent == 9
    assert progress.speed_bytes_per_second == pytest.approx(5_000_000)
    assert progress.restarted is True
    named = format_model_download_progress(progress, mirror_host="modelscope.ai")
    assert named.endswith("Hugging Face failed, downloading from modelscope.ai.")
    assert "retrying" not in named


def test_losing_the_downloader_at_the_end_is_not_a_restart():
    """The tab's process reference is dropped just before its timer stops, so
    the last poll may read the finished destination instead of the worker."""
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("large-v3", 0, from_downloader=True, now=0.0)
    tracker.measure(
        "large-v3",
        480_000_000,
        reported_total_bytes=_TABLE_BYTES,
        from_downloader=True,
        rate_bytes=480_000_000,
        now=1.0,
    )

    progress = tracker.measure("large-v3", 486_000_000, now=2.0)

    assert progress.restarted is False
    assert progress.downloaded_bytes == 486_000_000
    assert "mirror" not in format_model_download_progress(progress)


def test_a_new_download_of_the_same_model_forgets_the_restart():
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("large-v3", 0, from_downloader=True, now=0.0)
    tracker.measure("large-v3", 100_000_000, from_downloader=True, now=1.0)
    assert tracker.measure("large-v3", 1_000_000, now=2.0).restarted is True

    tracker.reset()
    tracker.reset("large-v3", 0, from_downloader=True, now=3.0)

    assert (
        tracker.measure("large-v3", 1_000, from_downloader=True, now=4.0).restarted
        is False
    )


def test_the_percentage_never_reads_one_hundred_before_the_download_is_complete():
    """Rounding: 99.5% and a resume with every file but one on disk both
    round to 100."""
    almost = measure_model_download_progress(
        "large-v3", 485_000_000, reported_total_bytes=486_000_000
    )
    done = measure_model_download_progress(
        "large-v3", 486_000_000, reported_total_bytes=486_000_000
    )
    resumed = measure_model_download_progress(
        "granite-5.0-470m-turboctc-multi",
        551_294_349,
        reported_total_bytes=551_295_497,
    )

    assert almost.fraction == pytest.approx(0.99794, abs=1e-4)
    assert almost.percent == 99
    assert resumed.percent == 99
    assert done.percent == 100
    assert "(99%)" in format_model_download_progress(almost)


def test_switching_to_the_worker_keeps_what_the_directory_already_showed():
    """A resume used to read nearly 100% and then 0% at the first event.

    The two sources describe the same bytes now -- the reported ones carry
    the baseline of files already complete -- so the high-water mark carries
    across the switch instead of being dropped with the source. Measured
    before the fix with `granite-speech-5.0-470m-turboctc`, its
    551,294,349-byte weight file complete and only the 1,148-byte config
    missing: directory growth said 100%, the worker's first event said 0%.
    """
    tracker = ModelDownloadSpeedTracker()
    tracker.reset("large-v3", 480_000_000, now=10.0)
    tracker.measure("large-v3", 480_000_000, now=11.0)

    reported = tracker.measure("large-v3", 480_000_000, from_downloader=True, now=12.0)
    dipped = tracker.measure("large-v3", 1_000, from_downloader=True, now=13.0)

    assert reported.percent == 99
    assert dipped.percent == 99


def test_a_restarted_download_moves_with_the_first_new_bytes(tmp_path):
    """What the user sees once the orphan is removed before the child starts.

    huggingface_hub 1.32.0 downloads to a process-unique
    `<etag>.<8 hex>.incomplete` and never reads one back, so the bytes a
    killed download left there are gone whatever the display says. With the
    orphan still on the disk the first directory sample counted it -- 34 of
    78 MB -- and the high-water mark then held that number until the restarted
    transfer had fetched it all over again. Cleared first, both sources start
    from the files that really are complete, and the line moves with the first
    new byte.
    """
    from stt_app.transcriber.local_faster_whisper import (
        estimate_cached_model_bytes,
        remove_orphaned_hub_partials,
    )

    completed_files = 2_280_516
    destination = tmp_path / "models--Systran--faster-whisper-large-v3"
    _write(destination / "blobs" / "config", completed_files)
    _write(destination / "blobs" / "model.1a2b3c4d.incomplete", 33_700_000)
    tracker = ModelDownloadSpeedTracker()

    remove_orphaned_hub_partials("large-v3", str(tmp_path))

    directory = tracker.measure(
        "large-v3", estimate_cached_model_bytes("large-v3", str(tmp_path)), now=0.0
    )
    baseline = completed_download_bytes("large-v3", destination)
    first_event = tracker.measure("large-v3", baseline, from_downloader=True, now=0.5)
    growing = [
        tracker.measure(
            "large-v3",
            baseline + step * 4_000_000,
            from_downloader=True,
            now=step * 1.0,
        ).percent
        for step in range(1, 5)
    ]

    assert first_event.percent == directory.percent
    assert growing == sorted(growing)
    assert growing[0] > directory.percent, "the first new bytes did not move it"


def test_the_rate_is_measured_inside_one_source_and_never_across_the_switch():
    """The peak carries over; the sample history does not.

    The two sources are read at different moments by different code, so the
    first pair spanning the switch would time a difference neither of them
    measured.
    """
    tracker = ModelDownloadSpeedTracker(window_seconds=5.0)
    tracker.reset("large-v3", 0, now=0.0)
    tracker.measure("large-v3", 10_000_000, now=1.0)
    before = tracker.measure("large-v3", 20_000_000, now=2.0)
    assert before.speed_bytes_per_second == 10_000_000

    tracker.measure("large-v3", 20_000_000, from_downloader=True, now=2.5)
    after = tracker.measure("large-v3", 100_000_000, from_downloader=True, now=3.0)

    # Half a second of the new source is less than `_MIN_RATE_SPAN_SECONDS`,
    # so the last honest rate stands. Reading across the switch would have
    # divided 100 MB by the three seconds since the download began: 33 MB/s.
    assert after.speed_bytes_per_second == 10_000_000


def test_a_burst_after_a_flat_stretch_is_not_reported_as_its_own_rate():
    """The pattern the field report produced, at the app's 500 ms poll.

    Directory growth under a chunk-reconstructing downloader is flat and then
    jumps; the old tracker divided the jump by the gap to the oldest smaller
    sample and printed a rate nobody transferred, then went back to
    "measuring speed" for the flat stretch after it.
    """
    tracker = ModelDownloadSpeedTracker(window_seconds=5.0)
    tracker.reset("large-v3", 0, now=0.0)
    at = 0.0
    seen: list[float | None] = []
    for step in range(1, 41):
        at = step * 0.5
        # 64 MB lands every 4 s, nothing in between.
        landed = (step // 8) * 64_000_000
        seen.append(tracker.measure("large-v3", landed, now=at).speed_bytes_per_second)

    measured = [rate for rate in seen if rate is not None]
    assert measured, "no rate was ever published"
    # The true average is 16 MB/s. A 5 s window straddles one or two of the
    # 4 s bursts, so it oscillates between 12.8 and 25.6 MB/s -- which is
    # what "the average over the last five seconds" means for input this
    # lumpy, and honest. What it can never be again is the instantaneous
    # 128 MB/s of one 64 MB burst divided by the 0.5 s poll it landed in.
    assert max(measured) <= 2 * 64_000_000 / 5.0, max(measured)
    # And once a rate exists it is never withdrawn again.
    first_rate = seen.index(measured[0])
    assert all(rate is not None for rate in seen[first_rate:])


def test_measuring_speed_only_ever_precedes_the_first_growth():
    tracker = ModelDownloadSpeedTracker(window_seconds=5.0)
    tracker.reset("large-v3", 0, now=0.0)

    # Eight seconds of metadata and reconstruction set-up: nothing arrives.
    quiet = [
        tracker.measure("large-v3", 0, now=step * 0.5).speed_bytes_per_second
        for step in range(1, 17)
    ]
    assert quiet == [None] * 16, "invented a 0.0 B/s rate before anything arrived"

    tracker.measure("large-v3", 10_000_000, now=8.5)
    running = tracker.measure("large-v3", 20_000_000, now=9.5)
    assert running.speed_bytes_per_second is not None

    # A stall after that is 0.0 B/s, which is the honest answer and not the
    # same sentence as "no measurement yet".
    stalled = tracker.measure("large-v3", 20_000_000, now=16.0)
    assert stalled.speed_bytes_per_second == 0.0


def test_the_tracker_publishes_an_eta_from_the_windowed_rate():
    tracker = ModelDownloadSpeedTracker(window_seconds=5.0)
    tracker.reset("large-v3", 0, now=0.0)
    for step in range(1, 11):
        progress = tracker.measure(
            "large-v3",
            step * 10_000_000,
            # Above the pinned 486 MB table figure, or the table would win as
            # the floor and the remaining bytes would be a different number.
            reported_total_bytes=600_000_000,
            now=step * 1.0,
        )

    assert progress.speed_bytes_per_second == 10_000_000
    assert progress.eta_seconds == 50.0
    assert "about 50 s left" in format_model_download_progress(progress)


def test_format_eta_is_coarse_and_silent_when_it_would_be_noise():
    assert format_eta(None) == ""
    assert format_eta(2.0) == ""
    assert format_eta(32.0) == "about 30 s left"
    assert format_eta(125.0) == "about 2 min left"
    assert format_eta(7200.0) == "over an hour left"


def test_format_model_download_progress_includes_rate_and_queue():
    progress = measure_model_download_progress(
        "large-v3",
        242_000_000,
        previous_bytes=142_000_000,
        previous_at=10.0,
        now=12.0,
    )

    text = format_model_download_progress(progress, queued_count=2)

    assert "242 of 486 MB" in text
    assert "approx. 50%" in text
    assert "50.0 MB/s" in text
    assert "400.0 Mbit/s" in text
    assert "2 models queued" in text


def test_format_model_download_progress_names_the_model_as_the_screen_does():
    progress = measure_model_download_progress(
        "granite-5.0-470m-turboctc-multi",
        212_000_000,
        reported_total_bytes=552_442_697,
        display_name="IBM Granite Speech 5.0 470M",
    )

    text = format_model_download_progress(progress)

    assert text.startswith("Downloading IBM Granite Speech 5.0 470M:")
    assert "granite-5.0-470m-turboctc-multi" not in text
    assert "212 of 552 MB (38%)" in text


def test_format_model_download_progress_can_include_text_bar():
    progress = measure_model_download_progress("large-v3", 242_000_000)

    text = format_model_download_progress(progress, include_progress_bar=True)

    assert "[#########.........]" in text


def test_format_download_queue_line_names_what_comes_next():
    assert format_download_queue_line([]) == ""
    assert format_download_queue_line(["Parakeet"]) == "Next: Parakeet"
    assert (
        format_download_queue_line(["Parakeet", "Fluid Speech Pro", "large-v3"])
        == "Next: Parakeet (+2 more)"
    )


# --- the bytes a resume does not fetch again -----------------------------


def _write(path: Path, size: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * size)
    return path


def test_the_baseline_counts_the_flat_layout_without_its_partials(tmp_path):
    """The ONNX models download into a flat `local_dir`.

    Its partials live under `.cache/huggingface/download` and reach the
    percentage through the per-file bar's `initial=`, so counting them here
    would count them twice.
    """
    destination = tmp_path / "granite-speech-5.0-470m-turboctc-multilingual-onnx"
    _write(destination / "config.json", 1_148)
    _write(destination / "onnx" / "model_int8.onnx", 4_000_000)
    _write(
        destination / ".cache" / "huggingface" / "download" / "tok.json.incomplete",
        900_000,
    )
    _write(
        destination / ".cache" / "huggingface" / "download" / "tok.json.metadata", 80
    )

    assert completed_download_bytes("granite-5.0-470m-turboctc-multi", destination) == (
        4_001_148
    )


def test_the_baseline_skips_partial_blobs(tmp_path):
    """faster-whisper downloads into `models--<repo>`.

    There a partial carries an `.incomplete` suffix beside the finished blob,
    and huggingface_hub resumes it and reports its bytes through the per-file
    bar's `initial=`.
    """
    destination = tmp_path / "models--Systran--faster-whisper-large-v3"
    _write(destination / "blobs" / "aaa", 3_000_000)
    _write(destination / "blobs" / "bbb.incomplete", 500_000)
    _write(destination / "refs" / "main", 40)

    assert completed_download_bytes("large-v3", destination) == 3_000_040


def test_the_baseline_counts_a_blob_copied_into_the_snapshot_once(tmp_path):
    """Without symlinks huggingface_hub *copies* a blob it did not just fetch.

    `_create_symlink(..., new_blob=False)` is the branch for a blob that is
    already in `blobs/` while its snapshot pointer is missing -- the state a
    download killed between the two leaves behind, and the one a resume then
    finds. On Windows without the symlink privilege it copies the blob to the
    snapshot path (`file_download.py` ~1253 and ~1304), so both files are
    real and the baseline counted the model twice: 3,000,000 bytes on disk,
    6,000,000 returned. A resume of a model whose weights are half that of
    the table then starts at 100%.

    A snapshot file whose size equals one already-counted blob's is that
    blob's copy, and each blob absorbs at most one such file. Two unrelated
    files of exactly the same size under-count one of them, which is the safe
    direction.
    """
    destination = tmp_path / "models--Systran--faster-whisper-large-v3"
    _write(destination / "blobs" / "aaa", 3_000_000)
    _write(destination / "snapshots" / "rev" / "model.bin", 3_000_000)
    _write(destination / "snapshots" / "rev" / "config.json", 1_148)

    assert completed_download_bytes("large-v3", destination) == 3_001_148


def test_the_baseline_counts_two_blobs_of_one_size_beside_one_copy(tmp_path):
    """The copy is absorbed once, not once per file of that size.

    Two files of the same size in one repo is ordinary (two small JSON files
    often are), and skipping every snapshot entry that matches any blob would
    lose the second file's bytes for good.
    """
    destination = tmp_path / "models--Systran--faster-whisper-large-v3"
    _write(destination / "blobs" / "aaa", 1_000)
    _write(destination / "blobs" / "bbb", 1_000)
    _write(destination / "snapshots" / "rev" / "vocabulary.txt", 1_000)

    assert completed_download_bytes("large-v3", destination) == 2_000


def test_the_baseline_does_not_follow_a_snapshot_symlink_into_its_blob(tmp_path):
    """Every snapshot entry points at a blob in the same tree, and `stat()`
    follows it -- counting the model twice.

    Skipped where Windows refuses the symlink (no Developer Mode and not an
    administrator, which is this developer's machine): huggingface_hub then
    *moves* a newly fetched blob to the snapshot path instead of linking it
    (`new_blob=True`), so there is one real file and nothing to skip. A blob
    it did not just fetch is copied rather than moved, which is the case the
    test above covers.
    """
    destination = tmp_path / "models--Systran--faster-whisper-large-v3"
    blob = _write(destination / "blobs" / "aaa", 3_000_000)
    snapshot = destination / "snapshots" / "rev"
    snapshot.mkdir(parents=True)
    try:
        (snapshot / "model.bin").symlink_to(blob)
    except OSError as exc:
        pytest.skip(f"this machine cannot create symlinks: {exc}")

    assert completed_download_bytes("large-v3", destination) == 3_000_000


def test_the_baseline_never_exceeds_the_models_own_size(tmp_path, monkeypatch):
    """A blob cache keeps the blobs of every revision it ever fetched.

    A repo re-uploaded upstream therefore leaves a full model's worth of
    bytes that the next download neither fetches again nor uses. Uncapped
    that is a download starting above 100%.

    The table size is shrunk to 1 MB for this test: the cap is `min(on-disk
    bytes, table size)`, so two blobs of the table's size prove it the same
    way as two 486 MB ones, which cost a second and half a gigabyte of RAM
    to write (measured here: a `truncate`d file on this NTFS volume was no
    cheaper, 1.9 s, so a sparse file is not an option).
    """
    table_bytes = 1_000_000
    monkeypatch.setitem(MODEL_ESTIMATED_SIZE_MB, "large-v3", 1)
    destination = tmp_path / "models--Systran--faster-whisper-large-v3"
    _write(destination / "blobs" / "old-revision", table_bytes)
    _write(destination / "blobs" / "older-revision", table_bytes)

    assert completed_download_bytes("large-v3", destination) == table_bytes


def test_the_baseline_of_a_destination_that_is_not_there_yet_is_zero(tmp_path):
    assert completed_download_bytes("large-v3", None) == 0
    assert completed_download_bytes("large-v3", tmp_path / "nothing") == 0


def test_the_offset_hook_adds_the_baseline_to_both_numbers():
    report = _Recorder()
    hook = offset_progress_hook(report, 551_294_349)

    hook(0, 1_148, 0)
    hook(1_148, 1_148, 1_148)

    assert report.seen == [
        (551_294_349, 551_295_497),
        (551_295_497, 551_295_497),
    ]


def test_the_offset_hook_passes_the_unknown_sentinel_through_untouched():
    """It means "stop believing me", not a byte count to shift."""
    report = _Recorder()

    offset_progress_hook(report, 551_294_349)(
        DOWNLOAD_PROGRESS_UNKNOWN,
        DOWNLOAD_PROGRESS_UNKNOWN,
        DOWNLOAD_PROGRESS_UNKNOWN,
    )

    assert report.seen == [(DOWNLOAD_PROGRESS_UNKNOWN, DOWNLOAD_PROGRESS_UNKNOWN)]


def test_the_offset_hook_is_the_hook_itself_when_there_is_nothing_to_add():
    report = _Recorder()

    assert offset_progress_hook(report, 0) is report
    assert offset_progress_hook(None, 42) is None


# --- the huggingface_hub seam -------------------------------------------


class _Recorder:
    """Collect what a progress hook is handed."""

    def __init__(self) -> None:
        self.seen: list[tuple[int, int]] = []
        self.transferred: list[int] = []

    def __call__(self, done: int, total: int, transferred: int) -> None:
        self.seen.append((done, total))
        self.transferred.append(transferred)


class _HubDriver:
    """Drive a `tqdm_class` the way `snapshot_download` drives it.

    Mirrors both installed versions: the aggregate reconstruct bar (named
    `huggingface_hub.snapshot_download`, `unit="B"`), the files-count bar the
    thread pool makes, and -- in 1.32.0 -- a second byte bar for the network
    transfer. Per-file progress reaches the aggregate through hub's own
    `_AggregatedTqdm`, which adds the file's size to `total`, refreshes, and
    forwards `initial` and every chunk as `update`.
    """

    def __init__(self, tqdm_class, *, with_transfer_bar: bool = False):
        self.aggregate = tqdm_class(
            desc="Reconstructing (incomplete total...)",
            disable=True,
            total=0,
            initial=0,
            unit="B",
            unit_scale=True,
            name=HUB_SNAPSHOT_PROGRESS_BAR_NAME,
        )
        self.transfer = None
        if with_transfer_bar:
            self.transfer = tqdm_class(
                desc="Downloading bytes",
                disable=True,
                total=0,
                initial=0,
                unit="B",
                unit_scale=True,
                name=f"{HUB_SNAPSHOT_PROGRESS_BAR_NAME}.transfer",
            )
        self.files = tqdm_class([], desc="Fetching 2 files", total=2, disable=True)

    def start_file(self, total, initial=0):
        self.aggregate.total = (self.aggregate.total or 0) + total
        if self.transfer is not None:
            self.transfer.total = (self.transfer.total or 0) + total
        self.aggregate.refresh()
        if initial:
            self.aggregate.update(initial)

    def chunk(self, size):
        self.aggregate.update(size)
        if self.transfer is not None:
            self.transfer.update(size)
        self.files.update(0)

    def network(self, size):
        """Bytes that crossed the network: hub's `update_transfer`."""
        assert self.transfer is not None
        self.transfer.update(size)

    def reconstructed(self, size):
        """Bytes hf_xet wrote to the file in order and flushed."""
        self.aggregate.update(size)


def test_the_hub_tqdm_class_reports_only_the_aggregate_byte_bar():
    report = _Recorder()
    driver = _HubDriver(hub_progress_tqdm_class(report))

    driver.start_file(1_000)
    driver.chunk(400)
    driver.start_file(551_294_349)
    driver.chunk(600)

    seen = report.seen
    assert seen[-1] == (1_000, 551_295_349)
    # Only the aggregate ever reports; the files-count bar's own updates and
    # its total of 2 must never be read as bytes.
    assert all(total in (0, 1_000, 551_295_349) for _done, total in seen)


def test_the_transfer_bar_of_the_newer_hub_is_not_counted_twice():
    """1.32.0 adds a second `unit="B"` bar beside the reconstruct bar.

    It counts what came over the network, which Xet deduplication makes
    smaller than the file; summing both would count most bytes twice, so the
    class matches the reconstruct bar's exact name.
    """
    report = _Recorder()
    driver = _HubDriver(hub_progress_tqdm_class(report), with_transfer_bar=True)

    driver.start_file(1_000_000)
    driver.chunk(250_000)
    driver.chunk(250_000)

    assert report.seen[-1] == (500_000, 1_000_000)


def test_the_network_bar_moves_the_percentage_while_the_file_is_still_in_pieces():
    """hf_xet counts a byte as reconstructed only once it was written to the
    file in order and flushed, so that bar moves in blocks of tens of
    megabytes; the transfer bar counts every chunk as it arrives.

    Measured 2026-12-07 on `granite-5.0-470m-turboctc-multi` (553 MB, 14 MB/s):
    the reconstruct bar read 2.5 MB for the first 12 s, then 113 MB, then
    202 MB, then 553 MB at the very end; the transfer bar rose by about
    1.4 MB every 0.1 s throughout.
    """
    report = _Recorder()
    driver = _HubDriver(hub_progress_tqdm_class(report), with_transfer_bar=True)

    driver.start_file(1_000_000)
    driver.reconstructed(5_000)
    for _ in range(5):
        driver.network(100_000)

    assert report.seen[-1] == (500_000, 1_000_000)
    assert report.transferred[-1] == 500_000


def test_the_file_catching_up_is_progress_and_not_throughput():
    """Xet deduplicates inside a file, so the network total ends below the
    file's size (505 of 553 MB) and the reconstruct bar jumps over the
    difference at the end. The jump is real progress; the rate must not see
    it."""
    report = _Recorder()
    driver = _HubDriver(hub_progress_tqdm_class(report), with_transfer_bar=True)
    driver.start_file(1_000_000)
    driver.network(910_000)
    assert report.seen[-1] == (910_000, 1_000_000)

    driver.reconstructed(1_000_000)

    assert report.seen[-1] == (1_000_000, 1_000_000)
    assert report.transferred[-1] == 910_000


def test_the_network_alone_never_reads_as_a_finished_download():
    """Only the reconstruct bar says every byte is in its file. Framing and
    retries can make the network bytes exceed the file's size before the last
    block is written, and a bar at 100% with a download still running reads as
    a hang."""
    report = _Recorder()
    driver = _HubDriver(hub_progress_tqdm_class(report), with_transfer_bar=True)
    driver.start_file(1_000_000)

    driver.network(1_020_000)

    done, total = report.seen[-1]
    assert done < total
    assert done >= 0.98 * total
    assert report.transferred[-1] == 1_020_000


def test_without_a_transfer_bar_the_file_bytes_are_the_throughput():
    """huggingface_hub 1.8.0 has one byte bar, and so does a plain HTTP
    download in 1.32.0 and later, where both bars get the same chunks."""
    report = _Recorder()
    driver = _HubDriver(hub_progress_tqdm_class(report))
    driver.start_file(1_000_000)

    driver.chunk(300_000)

    assert report.seen[-1] == (300_000, 1_000_000)
    assert report.transferred[-1] == 300_000


def test_a_file_served_from_the_local_chunk_cache_has_no_network_bytes():
    """Nothing crossed the network, but the file did fill up: the file count
    moves, the transfer count stays at zero (it is the rate's own series)."""
    report = _Recorder()
    driver = _HubDriver(hub_progress_tqdm_class(report), with_transfer_bar=True)
    driver.start_file(1_000_000)

    driver.reconstructed(400_000)

    assert report.seen[-1] == (400_000, 1_000_000)
    assert report.transferred[-1] == 0


def test_a_resumed_file_starts_at_the_bytes_already_on_disk():
    report = _Recorder()
    driver = _HubDriver(hub_progress_tqdm_class(report))

    driver.start_file(1_000_000, initial=400_000)
    driver.chunk(100_000)

    assert report.seen[-1] == (500_000, 1_000_000)


def test_a_resume_of_a_nearly_finished_download_reads_as_nearly_finished():
    """The whole chain for the case the reviewer reproduced.

    huggingface_hub returns a file that is already complete before it builds
    any bar, so the weight file reaches the `tqdm_class` neither as `done` nor
    as `total`: the only bar of this download is the 1,148-byte config. With
    the baseline added, the first event says 551 of 552 MB instead of 0.
    """
    baseline = 551_294_349
    report = _Recorder()
    driver = _HubDriver(hub_progress_tqdm_class(offset_progress_hook(report, baseline)))

    driver.start_file(1_148)
    driver.chunk(1_148)

    first = measure_model_download_progress(
        "granite-5.0-470m-turboctc-multi",
        report.seen[0][0],
        reported_total_bytes=report.seen[0][1],
    )
    last = measure_model_download_progress(
        "granite-5.0-470m-turboctc-multi",
        report.seen[-1][0],
        reported_total_bytes=report.seen[-1][1],
    )

    assert first.downloaded_bytes == baseline
    assert first.percent >= 99
    assert last.downloaded_bytes == baseline + 1_148


def _snapshot_download_driving_one_file(total: int, initial: int = 0):
    """Stand in for `snapshot_download`, fetching exactly one file."""

    def fake(_repo_id, **kwargs):
        tqdm_class = kwargs.get("tqdm_class")
        assert tqdm_class is not None, "no tqdm_class was installed"
        driver = _HubDriver(tqdm_class)
        driver.start_file(total, initial=initial)
        driver.chunk(total - initial)
        return "/snapshot"

    return fake


def test_download_model_snapshot_counts_the_files_already_on_disk(
    monkeypatch, tmp_path
):
    """The blob layout, through the real `download_model_snapshot`."""
    import huggingface_hub

    from stt_app.transcriber import local_faster_whisper

    destination = tmp_path / "models--Systran--faster-whisper-large-v3"
    _write(destination / "blobs" / "weights", 40_000_000)
    _write(destination / "blobs" / "tokenizer.incomplete", 7_000)
    monkeypatch.setattr(
        huggingface_hub,
        "snapshot_download",
        _snapshot_download_driving_one_file(10_000, initial=7_000),
    )
    # The stand-in writes no files; completeness is not what this counts.
    monkeypatch.setattr(local_faster_whisper, "_snapshot_missing", lambda *_a: [])
    report = _Recorder()

    local_faster_whisper.download_model_snapshot(
        "large-v3", str(tmp_path), progress_hook=report
    )

    # The complete blob is the baseline; the partial one is hub's `initial=`
    # and must not be counted twice.
    assert report.seen[-1] == (40_010_000, 40_010_000)


def test_download_webgpu_model_snapshot_counts_the_files_already_on_disk(
    monkeypatch, tmp_path
):
    """The flat `local_dir` layout, through the real ONNX download."""
    import huggingface_hub

    from stt_app.transcriber import local_webgpu_asr

    destination = tmp_path / "granite-speech-5.0-470m-turboctc-multilingual-onnx"
    _write(destination / "onnx" / "model_int8.onnx", 4_000_000)
    monkeypatch.setattr(
        huggingface_hub,
        "snapshot_download",
        _snapshot_download_driving_one_file(1_148),
    )
    monkeypatch.setattr(local_webgpu_asr, "_files_not_installed", lambda *_a: [])
    report = _Recorder()

    local_webgpu_asr.download_webgpu_model_snapshot(
        "granite-5.0-470m-turboctc-multi", str(tmp_path), progress_hook=report
    )

    assert report.seen[-1] == (4_001_148, 4_001_148)


def test_a_download_with_no_hook_installs_nothing_and_scans_nothing(
    monkeypatch, tmp_path
):
    """The transcribers' own load-path downloads and `download_model.py`.

    They pass no hook, so neither the bar nor the baseline scan of the
    destination may run for them.
    """
    import huggingface_hub

    from stt_app.transcriber import local_faster_whisper

    seen: list[dict] = []
    monkeypatch.setattr(
        huggingface_hub,
        "snapshot_download",
        lambda _repo_id, **kwargs: (seen.append(kwargs), "/snapshot")[1],
    )
    monkeypatch.setattr(
        local_faster_whisper,
        "completed_download_bytes",
        lambda *_args: pytest.fail("scanned the destination with no hook"),
    )
    monkeypatch.setattr(local_faster_whisper, "_snapshot_missing", lambda *_a: [])

    local_faster_whisper.download_model_snapshot("large-v3", str(tmp_path))

    assert "tqdm_class" not in seen[0]


def test_a_reporting_hook_that_raises_cannot_break_the_download():
    def explode(_done, _total, _transferred):
        raise RuntimeError("no")

    driver = _HubDriver(hub_progress_tqdm_class(explode))
    driver.start_file(1_000)
    driver.chunk(500)


def test_no_hook_means_no_tqdm_class_at_all():
    assert hub_progress_tqdm_class(None) is None


def test_report_unknown_download_progress_is_silent_and_optional():
    report = _Recorder()
    report_unknown_download_progress(None)
    report_unknown_download_progress(report)

    assert report.seen == [(DOWNLOAD_PROGRESS_UNKNOWN, DOWNLOAD_PROGRESS_UNKNOWN)]


def test_a_slow_transfer_rate_reads_in_kilobytes_not_as_zero_megabytes():
    # A download's slow tail (or a throttled proxy) used to read
    # "0.0 MB/s (0.3 Mbit/s)" -- a stalled download to the eye while it moves.
    assert format_transfer_rate(40_000) == "40 kB/s (0.3 Mbit/s)"
    assert format_transfer_rate(999_499) == "999 kB/s (8.0 Mbit/s)"
    assert format_transfer_rate(12_500_000) == "12.5 MB/s (100.0 Mbit/s)"
