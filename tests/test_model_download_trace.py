"""A whole Xet download, replayed through every layer between hub and screen.

No network: a fake transfer drives huggingface_hub's `tqdm_class` the way
`snapshot_download` and hf_xet do, and what comes out is read the way the
Models tab reads it (one poll every 500 ms of the worker's latest sample).

The shape is the one measured on 2026-12-07 with the real
`qwertz92/granite-speech-5.0-470m-turboctc-multilingual-onnx` (553,001,889
bytes in one file, 14 MB/s): the transfer bar rises smoothly to 505 MB, which
is less than the file because Xet deduplicates inside it, while the
reconstruct bar sits at 2.5 MB for 12 s and then reports 113, 202, 317 and
finally 553 MB in single steps.
"""

import itertools
import json
import types

import pytest
from test_model_download_progress import _HubDriver

import stt_app.local_model_download as local_model_download
import stt_app.local_model_download_worker as worker
from stt_app.model_download_progress import (
    ModelDownloadSpeedTracker,
    hub_progress_tqdm_class,
)

_MODEL = "granite-5.0-470m-turboctc-multi"
_FILE_BYTES = 553_001_889
_NETWORK_BYTES = 505_288_753
_RATE = 14_000_000
_STEP_S = 0.1
_POLL_S = 0.5
# (network bytes received so far, file bytes hf_xet has written in order by then)
_RECONSTRUCTED_AT = (
    (3_000_000, 2_500_000),
    (151_000_000, 113_000_000),
    (456_000_000, 201_800_000),
    (490_000_000, 317_100_000),
)


class _Screen:
    """The parent's side: the reader's latest sample, polled by a tracker."""

    def __init__(self, monkeypatch):
        self.now = 0.0
        self.sample = None
        self.state = local_model_download._ProgressState()
        self.tracker = ModelDownloadSpeedTracker()
        self.tracker.reset(_MODEL, 0, from_downloader=True, now=0.0)
        self.polls: list[tuple[float, int, float | None]] = []
        monkeypatch.setattr(worker, "_emit", self._receive)
        # The reader stamps each sample with `time.monotonic()`; replay time.
        monkeypatch.setattr(
            local_model_download, "time", types.SimpleNamespace(monotonic=self.clock)
        )

    def clock(self):
        return self.now

    def _receive(self, event):
        sample = local_model_download._sample_from_event(
            json.dumps(event), self.state, _MODEL
        )
        self.sample = sample

    def poll(self, now):
        sample = self.sample
        if sample is None:
            return
        progress = self.tracker.measure(
            _MODEL,
            sample.downloaded_bytes,
            reported_total_bytes=sample.total_bytes,
            from_downloader=True,
            rate_bytes=sample.transferred_bytes,
            reading_at=sample.measured_at,
            now=now,
        )
        self.polls.append((now, progress.percent, progress.speed_bytes_per_second))


def _replay_one_xet_download(monkeypatch):
    screen = _Screen(monkeypatch)
    reporter = worker.ProgressReporter(min_interval_s=0.0)
    driver = _HubDriver(
        hub_progress_tqdm_class(reporter.report), with_transfer_bar=True
    )
    driver.start_file(_FILE_BYTES)

    network = 0
    reconstructed_steps = list(_RECONSTRUCTED_AT)
    reconstructed = 0
    now = 0.0
    next_poll = _POLL_S
    while network < _NETWORK_BYTES:
        now += _STEP_S
        screen.now = now
        chunk = min(int(_RATE * _STEP_S), _NETWORK_BYTES - network)
        network += chunk
        driver.network(chunk)
        while reconstructed_steps and network >= reconstructed_steps[0][0]:
            target = reconstructed_steps.pop(0)[1]
            driver.reconstructed(target - reconstructed)
            reconstructed = target
        if now >= next_poll:
            screen.poll(now)
            next_poll += _POLL_S
    # hf_xet flushes the rest of the file when the last network byte is in.
    now += _STEP_S
    screen.now = now
    driver.reconstructed(_FILE_BYTES - reconstructed)
    reporter.flush()
    screen.poll(now)
    return screen


@pytest.fixture(name="polls")
def _polls(monkeypatch):
    return _replay_one_xet_download(monkeypatch).polls


def test_the_percentage_never_goes_backwards(polls):
    percents = [percent for _now, percent, _rate in polls]

    assert percents == sorted(percents)


def test_the_percentage_moves_at_least_every_two_seconds(polls):
    last_change_at = polls[0][0]
    previous = polls[0][1]
    for now, percent, _rate in polls[1:]:
        if percent != previous:
            last_change_at = now
            previous = percent
        assert now - last_change_at <= 2.0, (now, percent)


def test_only_the_file_catching_up_at_the_end_jumps_more_than_five_points(polls):
    """The last step is 91% to 100%: the deduplicated 48 MB that never cross
    the network appear in the file at once. Everything before it is the
    network, 14 MB/s of 553 MB is 2.5 points a second."""
    rises = [b[1] - a[1] for a, b in itertools.pairwise(polls)]

    assert all(rise <= 5 for rise in rises[:-1])
    assert rises[-1] <= 9


def test_it_reads_one_hundred_only_when_the_file_is_complete(polls):
    assert polls[-1][1] == 100
    assert all(percent < 100 for _now, percent, _rate in polls[:-1])


def test_the_rate_is_the_throughput_of_the_network(polls):
    settled = [rate for now, _percent, rate in polls if now >= 3.0]

    assert settled
    assert all(rate == pytest.approx(_RATE, rel=0.15) for rate in settled)


_PLAIN_HTTP_BYTES = 553_001_889
_PLAIN_HTTP_RATE = 4_000_000
_PLAIN_HTTP_CHUNK = 10 * 1024 * 1024


def _replay_one_plain_http_download(monkeypatch):
    """Hub 1.33 `http_get` without hf_xet: both bars get every 10 MiB chunk at
    once, so the percentage and the rate see the same staircase."""
    screen = _Screen(monkeypatch)
    reporter = worker.ProgressReporter(min_interval_s=0.0)
    driver = _HubDriver(
        hub_progress_tqdm_class(reporter.report), with_transfer_bar=True
    )
    driver.start_file(_PLAIN_HTTP_BYTES)

    received = 0
    now = 0.0
    next_poll = _POLL_S
    while received < _PLAIN_HTTP_BYTES:
        chunk = min(_PLAIN_HTTP_CHUNK, _PLAIN_HTTP_BYTES - received)
        # The chunk is complete after it has crossed the line.
        arrival = now + chunk / _PLAIN_HTTP_RATE
        while next_poll <= arrival:
            screen.now = next_poll
            screen.poll(next_poll)
            next_poll += _POLL_S
        now = arrival
        screen.now = now
        received += chunk
        driver.chunk(chunk)
    reporter.flush()
    screen.poll(now)
    return screen


def test_plain_http_reads_the_rate_of_the_line_not_the_chunk_gaps(monkeypatch):
    polls = _replay_one_plain_http_download(monkeypatch).polls

    settled = [rate for now, _percent, rate in polls if now >= 10.0]
    assert settled
    assert all(rate == pytest.approx(_PLAIN_HTTP_RATE, rel=0.1) for rate in settled)


def test_plain_http_percentage_never_goes_backwards_and_ends_at_one_hundred(
    monkeypatch,
):
    percents = [
        percent
        for _now, percent, _rate in _replay_one_plain_http_download(monkeypatch).polls
    ]

    assert percents == sorted(percents)
    assert percents[-1] == 100
    assert all(percent < 100 for percent in percents[:-1])


def test_bytes_served_from_the_local_chunk_cache_are_not_network_bytes(monkeypatch):
    """A file satisfied from hf_xet's chunk cache appears in the file count at
    once and never crosses the network. The rate is measured on the network
    count alone: counting the cached 200 MB as transferred left the real
    transfer that followed at 0 B/s until it had passed 200 MB (reviewer's
    finding; simulated at 7 MB/s, the figure was 15 s of "measuring speed")."""
    screen = _Screen(monkeypatch)
    reporter = worker.ProgressReporter(min_interval_s=0.0)
    driver = _HubDriver(
        hub_progress_tqdm_class(reporter.report), with_transfer_bar=True
    )
    driver.start_file(553_000_000)
    driver.reconstructed(200_000_000)
    now = 0.0
    network = 0
    while network < 150_000_000:
        now += _STEP_S
        screen.now = now
        driver.network(700_000)
        network += 700_000
        if round(now / _STEP_S) % 5 == 0:
            screen.poll(now)

    settled = [rate for at, _percent, rate in screen.polls if at >= 3.0]
    assert settled
    assert all(rate == pytest.approx(7_000_000, rel=0.15) for rate in settled)
