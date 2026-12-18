from __future__ import annotations

import io
import logging
import math
import threading
import time
import wave
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import numpy as np
import sounddevice as sd

from .audio_devices import (
    SYSTEM_DEFAULT_INPUT_DEVICE,
    AudioSystemUnavailableError,
    InputDeviceNotFoundError,
    NoInputDeviceError,
    input_stream_extra_settings,
    portaudio_guard,
    register_live_stream,
    unregister_live_stream,
)
from .config import (
    AUDIO_BACKLOG_DRIFT_PER_S,
    AUDIO_BACKLOG_TOLERANCE_S,
    AUDIO_BLOCK_DURATION_MS,
    AUDIO_BUFFER_EVIDENCE_RATIO,
    AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS,
    AUDIO_CHANNELS,
    AUDIO_INPUT_BUFFER_S,
    AUDIO_NO_SIGNAL_LEVEL,
    AUDIO_SAMPLE_RATE,
    AUDIO_STEADY_MAX_GAP_BLOCKS,
    AUDIO_STEADY_PACE_GAPS,
    AUDIO_STEADY_PACE_MAX_RATIO,
    AUDIO_STEADY_PACE_MIN_RATIO,
    AUDIO_STOP_DRAIN_CATCH_UP_RATE,
    AUDIO_STOP_DRAIN_MAX_S,
    AUDIO_STOP_DRAIN_PACE_WINDOW_S,
)
from .persistence import atomic_write_bytes
from .vad import EnergyVad

# The clock every capture timing is measured with; tests replace it.
_clock = time.perf_counter
# Wall-clock marks at which `audio_capture_stats` reports how much audio had
# arrived: a starved callback thread shows as 0.00 where a healthy one shows
# about 0.9, 1.9 and 2.9 s.
_EARLY_AUDIO_MARKS_S = (1.0, 2.0, 3.0)
# How many leading seconds of a recording `audio_capture_stats` gives the
# level of: "my voice only starts 2 s in" is then readable from the log --
# quiet seconds that arrived, against seconds that did not (`audio_s`).
_LEVEL_SECONDS = 3
# While `stop` waits for a backlog, how often it asks PortAudio whether the
# stream still runs: a stream that stopped owes nothing.
_DRAIN_ACTIVE_CHECK_S = 0.25


def _first_callback_hard_limit_s() -> float:
    """The first-callback watchdog's hard limit, which also bounds a stop's
    backlog wait."""
    return AUDIO_CAPTURE_FIRST_CALLBACK_HARD_TIMEOUT_MS / 1000


class AudioCaptureError(RuntimeError):
    """Recording could not be started.

    ``audio_system_unavailable`` marks the one cause the app can repair by
    itself -- PortAudio not answering -- so the controller can trigger a
    re-enumeration instead of leaving every following recording to fail the
    same way.
    """

    def __init__(
        self,
        message: str,
        *,
        audio_system_unavailable: bool = False,
    ) -> None:
        super().__init__(message)
        self.audio_system_unavailable = audio_system_unavailable


def _close_input_stream(
    stream,
    *,
    logger: logging.Logger | None,
    context: str,
    stop_first: bool = True,
) -> None:
    """Best-effort close that never skips close() when stop() fails."""
    if stop_first:
        try:
            stream.stop()
        except Exception:
            if logger is not None:
                logger.exception("Failed to stop %s", context)
    try:
        stream.close()
    except Exception:
        if logger is not None:
            logger.exception("Failed to close %s", context)
    # The stream object is abandoned either way; keeping a failed close
    # registered would block device re-enumeration forever.
    unregister_live_stream(stream)


def _open_input_stream(
    *,
    sample_rate: int,
    channels: int,
    block_size: int,
    device_index: int | None,
    callback: Callable,
    logger: logging.Logger | None,
) -> tuple[sd.InputStream, float]:
    """Construct (not start) a microphone stream with a stall-sized buffer.

    Returns the stream and the buffer it was given: `AUDIO_INPUT_BUFFER_S`,
    or 0.0 when the driver refused it and the default (about 0.1-0.2 s, a
    size PortAudio does not report: `stream.latency` answered 0.100 s for
    every request on MME, measured 2026-10-10) applies.

    The one place both opens -- `AudioCapture`'s cold stream and the warm
    stream -- get their parameters from. ``latency`` is PortAudio's input
    buffer (see `AUDIO_INPUT_BUFFER_S`): the device default holds about
    0.1-0.2 s, so a callback thread that is not scheduled for longer loses
    everything said meanwhile. A driver that refuses the large buffer is opened with its
    default rather than not at all, and the log says so.
    """
    settings = {
        "samplerate": sample_rate,
        "channels": channels,
        "dtype": "float32",
        "blocksize": block_size,
        "device": device_index,
        "extra_settings": input_stream_extra_settings(device_index),
        "callback": callback,
    }
    try:
        return sd.InputStream(latency=AUDIO_INPUT_BUFFER_S, **settings), (
            AUDIO_INPUT_BUFFER_S
        )
    except sd.PortAudioError as exc:
        if logger is not None:
            logger.warning(
                "audio_input_buffer_refused buffer_s=%.0f error=%s; opening with "
                "the device's default buffer, which a CPU stall overflows",
                AUDIO_INPUT_BUFFER_S,
                exc,
            )
        return sd.InputStream(**settings), 0.0


def _stream_is_active(stream) -> bool | None:
    """PortAudio's answer whether ``stream`` still runs; None when unknown."""
    if stream is None:
        return None
    try:
        return bool(stream.active)
    except Exception:
        return None


@dataclass(frozen=True, slots=True)
class CaptureHealth:
    """A running capture's state as `AudioCapture.health` reads it.

    `silent_s`: seconds since this capture's last block, None before its
    first (the first-callback watchdog's phase). `no_signal_s`: seconds of
    audio received since the last block that rose to `AUDIO_NO_SIGNAL_LEVEL`
    (since the start before any did): consecutive digital silence.
    `signal_seen`: whether any block so far rose to it.
    """

    silent_s: float | None
    no_signal_s: float
    signal_seen: bool


class _CaptureTiming:
    """How one capture's blocks arrived, against the wall clock.

    Owned by `AudioCapture` and touched only under its lock. A starved
    callback thread and a silent user look the same in the audio; they do
    not here: the first block comes late, the gaps between blocks grow, and
    the audio falls behind the wall clock until the burst catches up.
    """

    def __init__(self, sample_rate: int) -> None:
        self.sample_rate = sample_rate
        # When audio for this capture began to count: just before the warm
        # attach, or once a cold stream's `start()` returned.
        self.anchor: float | None = None
        self.first_block_at: float | None = None
        self.last_block_at: float | None = None
        self.max_gap_s = 0.0
        self.blocks = 0
        self.frames = 0
        self.status_flags = 0
        self.overflows = 0
        self.early_audio_s: list[float | None] = [None] * len(_EARLY_AUDIO_MARKS_S)
        # Seconds since the warm stream's previous callback when this capture
        # attached; None for a cold stream, inf for a warm one that never ran.
        self.warm_attach_gap_s: float | None = None
        self.drain_s = 0.0
        self.drain_frames = 0
        self.reported = False
        # (arrival time, frames, deficit right after it) of the latest blocks,
        # one more than the gaps the steady-pace test looks at.
        self._recent: deque[tuple[float, int, float]] = deque(
            maxlen=AUDIO_STEADY_PACE_GAPS + 1
        )
        # The deficit (audio owed by the wall clock minus audio received)
        # taken as lost for good, plus the stream's own latency -- never a
        # backlog. 0 until the first steady second; see `record_block`.
        self.settled_deficit_s = 0.0
        # The PortAudio buffer this capture's stream was opened with (0.0
        # when the driver refused `AUDIO_INPUT_BUFFER_S`); the evidence of a
        # loss seen so far (overflow flags, gaps the buffer could not hold),
        # and that count when the settled deficit last rose.
        self.buffer_s = AUDIO_INPUT_BUFFER_S
        self._loss_evidence = 0
        self._loss_evidence_at_settle = 0
        # Sum of squared samples and frames of each of the first
        # `_LEVEL_SECONDS` seconds of audio received, by position in the
        # recording, not by wall time.
        self._level_energy = [0.0] * _LEVEL_SECONDS
        self._level_frames = [0] * _LEVEL_SECONDS
        # Whether any block so far rose to `AUDIO_NO_SIGNAL_LEVEL`, and the
        # frames received since the last one that did: digital silence (a
        # muted or dead endpoint, a headset's noise gate), which no quiet
        # room produces.
        self.signal_seen = False
        self.frames_without_signal = 0

    def record_block(
        self, now: float, frames: int, status, energy: float, signal_energy: float
    ) -> None:
        """Account one block with separate diagnostic and usable energies."""
        elapsed = 0.0 if self.anchor is None else now - self.anchor
        for index, mark in enumerate(_EARLY_AUDIO_MARKS_S):
            if self.early_audio_s[index] is None and elapsed >= mark:
                self.early_audio_s[index] = self.frames / self.sample_rate
        if self.first_block_at is None:
            self.first_block_at = now
        if self.last_block_at is not None:
            gap_s = now - self.last_block_at
            self.max_gap_s = max(self.max_gap_s, gap_s)
            if self.buffer_s > 0 and gap_s >= self.effective_buffer_s():
                # Review round 3 F1: WASAPI drops what its buffer cannot
                # hold without the overflow flag; a stall that long is the
                # evidence instead.
                self._loss_evidence += 1
        self.last_block_at = now
        self.blocks += 1
        if frames > 0 and signal_energy >= (AUDIO_NO_SIGNAL_LEVEL**2) * frames:
            self.signal_seen = True
            self.frames_without_signal = 0
        else:
            self.frames_without_signal += max(0, frames)
        second = self.frames // self.sample_rate
        if second < _LEVEL_SECONDS:
            self._level_energy[second] += energy
            self._level_frames[second] += frames
        self.frames += frames
        if status:
            self.status_flags += 1
            if getattr(status, "input_overflow", False):
                self.overflows += 1
                self._loss_evidence += 1
        if self.anchor is not None:
            self._recent.append((now, frames, self.deficit_s(now - self.anchor)))
            if self._at_steady_pace():
                self._settle(min(entry[2] for entry in self._recent))

    def close_marks(self, wall_s: float) -> None:
        """At the stop: a mark the recording outlasted with no block after it
        gets all the audio that had arrived by then."""
        for index, mark in enumerate(_EARLY_AUDIO_MARKS_S):
            if self.early_audio_s[index] is None and wall_s >= mark:
                self.early_audio_s[index] = self.audio_s()

    def audio_s(self) -> float:
        return self.frames / self.sample_rate

    def deficit_s(self, wall_s: float) -> float:
        """Audio the wall clock says was captured, minus audio received."""
        return wall_s + self.pre_attach_s() - self.audio_s()

    def _at_steady_pace(self) -> bool:
        """Whether the latest gaps came at the pace the audio was captured.

        Over `AUDIO_STEADY_PACE_GAPS` gaps, not one: a burst slowed down by
        load has single gaps of a block length, and a device delivering
        blocks in pairs has none (see the constants in `config`).
        """
        if len(self._recent) < AUDIO_STEADY_PACE_GAPS + 1:
            return False
        carried_s = sum(entry[1] for entry in list(self._recent)[1:]) / self.sample_rate
        if carried_s <= 0:
            return False
        times = [entry[0] for entry in self._recent]
        block_s = carried_s / AUDIO_STEADY_PACE_GAPS
        if max(b - a for a, b in pairwise(times)) > (
            AUDIO_STEADY_MAX_GAP_BLOCKS * block_s
        ):
            return False
        ratio = (times[-1] - times[0]) / carried_s
        return AUDIO_STEADY_PACE_MIN_RATIO <= ratio <= AUDIO_STEADY_PACE_MAX_RATIO

    def _settle(self, deficit_s: float) -> None:
        """A steady second measured `deficit_s`; take what is proven lost.

        Lower is always taken: the stream caught up. Higher needs evidence,
        because a steady pace alone is none: on the real MME microphone under
        CPU load plus a busy Python thread, the stream delivered at exactly
        real-time pace for 1-2 s after a 4 s stall, the deficit flat at 4 s,
        and only then sent the backlog as a burst (2026-10-10). The evidence,
        since the deficit last rose, is an input-overflow flag -- MME raises
        it when it drops audio -- or a gap between blocks the buffer could
        not hold (`effective_buffer_s`; WASAPI drops without the flag);
        without either, only a deficit larger than the buffer could hold is
        lost, by its excess (all of it with a refused buffer, `buffer_s` 0).
        """
        if deficit_s <= self.settled_deficit_s or (
            self._loss_evidence > self._loss_evidence_at_settle
        ):
            self.settled_deficit_s = deficit_s
            self._loss_evidence_at_settle = self._loss_evidence
            return
        self.settled_deficit_s = max(
            self.settled_deficit_s, deficit_s - self.effective_buffer_s()
        )

    def effective_buffer_s(self) -> float:
        """What the stream's buffer can be relied on to hold.

        Less than was asked for: WASAPI held about 18 s of the 20 s request
        (an 18 s stall lost 0.10 s, a 24 s one 6.0 s) and still reported
        `stream.latency` 20.1 (review round 3, 2026-10-10).
        """
        return self.buffer_s * AUDIO_BUFFER_EVIDENCE_RATIO

    def backlog_s(self, wall_s: float) -> float:
        """Audio a starved callback thread still owes at `wall_s`: the deficit
        beyond the settled one."""
        return self.deficit_s(wall_s) - self.settled_deficit_s

    def pre_attach_s(self) -> float:
        """Audio from before a warm attach that the first burst carries.

        The warm stream's silence at the attach, which a stalled callback
        thread delivers with the rest (one block or less when healthy); 0
        for a cold stream and for a warm one that never called back.
        """
        gap = self.warm_attach_gap_s
        if gap is None or gap == float("inf"):
            return 0.0
        return min(gap, self.effective_buffer_s())

    def backlog_tolerance_s(self, wall_s: float) -> float:
        return AUDIO_BACKLOG_TOLERANCE_S + AUDIO_BACKLOG_DRIFT_PER_S * wall_s

    def level_by_second(self) -> str:
        """RMS level of each leading second in dBFS, "/"-joined: "-" for a
        second the recording did not reach, "zero" for one of digital zeros
        only -- what a driver inserts, never what a microphone hears -- and
        "invalid" for one holding a NaN or infinite sample, which must not
        raise inside `stop()` (review 2026-10-23)."""
        parts = []
        for energy, frames in zip(self._level_energy, self._level_frames, strict=True):
            if frames == 0:
                parts.append("-")
            elif not math.isfinite(energy):
                parts.append("invalid")
            elif energy <= 0.0:
                parts.append("zero")
            else:
                parts.append(str(round(10 * math.log10(energy / frames))))
        return "/".join(parts)

    def log(self, logger: logging.Logger, *, warm: bool, wall_s: float) -> None:
        # With the pre-attach audio a warm burst carries, as the stop counts it.
        deficit_s = self.deficit_s(wall_s)
        first_ms = (
            "none"
            if self.first_block_at is None or self.anchor is None
            # A block delivered inside a cold `start()` precedes the anchor.
            else str(max(0, round((self.first_block_at - self.anchor) * 1000)))
        )
        early = "/".join(
            "-" if value is None else f"{value:.2f}" for value in self.early_audio_s
        )
        if self.warm_attach_gap_s is None:
            attach_gap = "n/a"
        elif self.warm_attach_gap_s == float("inf"):
            attach_gap = "never"
        else:
            attach_gap = str(round(self.warm_attach_gap_s * 1000))
        starved = (
            deficit_s > self.backlog_tolerance_s(wall_s)
            or self.max_gap_s > AUDIO_BACKLOG_TOLERANCE_S
            or self.overflows > 0
        )
        (logger.warning if starved else logger.info)(
            "audio_capture_stats warm=%s first_callback_ms=%s callbacks=%d "
            "audio_s=%.2f wall_s=%.2f deficit_s=%.2f settled_deficit_s=%.2f "
            "max_gap_ms=%d overflows=%d "
            "status_flags=%d audio_by_1s_2s_3s=%s level_dbfs_by_second=%s "
            "warm_attach_gap_ms=%s stop_drain_ms=%d stop_drain_recovered_s=%.2f%s",
            warm,
            first_ms,
            self.blocks,
            self.audio_s(),
            wall_s,
            deficit_s,
            self.settled_deficit_s,
            round(self.max_gap_s * 1000),
            self.overflows,
            self.status_flags,
            early,
            self.level_by_second(),
            attach_gap,
            round(self.drain_s * 1000),
            self.drain_frames / self.sample_rate,
            (
                " (audio arrived late or not at all: PortAudio's callback "
                "thread did not run on time, typically CPU load or a scanner)"
                if starved
                else ""
            ),
        )


@dataclass(frozen=True, slots=True)
class _WarmAttachment:
    anchor: float
    callback_gap_s: float
    buffer_s: float


class WarmMicrophoneStream:
    """Keeps one PortAudio input stream open so recording starts instantly.

    On locked-down machines (EDR/GPO-hooked audio stacks) opening and starting
    an ``InputStream`` can take seconds, and everything spoken before the
    stream runs is lost. With a warm stream the device is opened once; a
    recording merely attaches itself as the consumer of the already-running
    callback, which is effectively instant. The trade-off is that the
    microphone stays open (Windows shows the in-use indicator), which is why
    this is opt-in via the ``keep_microphone_warm`` setting.
    """

    def __init__(
        self,
        sample_rate: int = AUDIO_SAMPLE_RATE,
        channels: int = AUDIO_CHANNELS,
        block_duration_ms: int = AUDIO_BLOCK_DURATION_MS,
        logger: logging.Logger | None = None,
        device_provider: Callable[[], tuple[str, int | None]] | None = None,
        selected_key_provider: Callable[[], str] | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.block_size = int(sample_rate * block_duration_ms / 1000)
        self._logger = logger
        # Called at every stream open; returns (persisted device key, PortAudio
        # index) so a restart after a device change resolves freshly instead of
        # reusing an index that re-enumeration may have invalidated.
        self._device_provider = device_provider
        # The persisted key alone, read before the resolution above starts.
        # `opening_device_key` is published from it, so a save that changes
        # the microphone while the open is still inside the device query --
        # milliseconds to seconds on the stacks this feature exists for --
        # can tell the open apart from one that resolves the new selection.
        # Published only from the resolved key, it stayed None for the whole
        # of that query and the save asked for no restart: the open finished
        # on the old microphone, `attach` refused it, and every recording
        # cold-opened until the next save.
        self._selected_key_provider = selected_key_provider
        self._lock = threading.Lock()
        self._stream = None
        self._consumer: Callable | None = None
        self._starting = False
        self._generation = 0
        self._opened_device_key: str | None = None
        self._default_device_epoch = object()
        self._opened_default_device_epoch: object | None = None
        # The key the open in flight resolved, so a settings save can tell
        # "still opening the microphone I selected" from "opening another".
        self._opening_device_key: str | None = None
        self._pending_restart = False
        self._pending_close = False
        self._retry_dead_stream = False
        # Set by `close` and never cleared: the controller drops its
        # reference to a stream it closes and builds a fresh one when the
        # feature returns, so an open that passed its gate after `close`
        # would be a microphone nothing references. The generation bump
        # refuses only a reopen that carries a generation; the settings
        # save's retry and the refresh worker's reopen carry none.
        self._closed = False
        # Streams handed off for closing but not yet taken by a closer, and
        # the number a closer is working on right now; `close_if_idle` waits
        # on `_idle` until both are zero and no open is in flight.
        self._retiring: list = []
        self._closes_in_flight = 0
        self._idle = threading.Condition(self._lock)
        # Identifies the physical stream used by the native callback. An
        # open attempt gets its own identity even if the restart generation
        # did not change. Publish and retire it under the same lock as the
        # consumer and the callback timestamp.
        self._stream_callback_token: object | None = None
        self._last_callback_at: float | None = None
        self._buffer_s = AUDIO_INPUT_BUFFER_S

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._stream is not None

    @property
    def opened_device_key(self) -> str | None:
        """Persisted device key the running stream was opened with; None if idle."""
        with self._lock:
            return self._opened_device_key if self._stream is not None else None

    _CLOSE_WAIT_S = 10.0
    # `close_if_idle` closes at most this many streams itself before it gives
    # up: each own close re-arms `_CLOSE_WAIT_S`, so without a count a restart
    # landing during every close kept the call going as long as it kept coming.
    _MAX_OWN_CLOSES = 4
    # `close` runs on the Qt thread at shutdown, so its wait for a helper's
    # close is short; `close_if_idle` runs off Qt and waits `_CLOSE_WAIT_S`.
    _CLOSE_JOIN_S = 2.5

    @property
    def is_opening(self) -> bool:
        """True while an open is in flight; `opened_device_key` is None then too."""
        with self._lock:
            return self._starting

    @property
    def opening_device_key(self) -> str | None:
        """Device key the open in flight is opening; None when idle.

        `opened_device_key` is None for the whole of an open, so a save that
        compared it with the selected microphone restarted the open on every
        save -- an opacity or hotkey change discarded the in-flight open and
        paid the cold-open latency twice. This is the selected key as the
        open read it (see `selected_key_provider`), so a save can compare
        against what the open is actually going to produce. It is None only
        between the open passing its gate and that read, a couple of
        statements; an open that has not read the settings yet resolves the
        saved ones when it does.
        """
        with self._lock:
            return self._opening_device_key if self._starting else None

    def device_state(self) -> tuple[str | None, str | None, bool]:
        """`(opened_device_key, opening_device_key, is_opening)` in one read.

        Three property reads are three lock acquisitions with gaps between
        them, in which an open can finish or a restart begin, and the caller
        then reasons about a state no moment had.
        """
        with self._lock:
            opened = self._opened_device_key if self._stream is not None else None
            opening = self._opening_device_key if self._starting else None
            return opened, opening, self._starting

    def ensure_started(self, *, generation: int | None = None) -> bool:
        """Open and start the shared stream if needed. Safe off the UI thread.

        ``generation`` is passed by a restart helper and by the retry a
        pending restart schedules: the open is refused once the generation
        has moved since the restart was requested, because whoever bumped it
        -- a newer restart, `close_if_idle` ahead of a device re-enumeration,
        or `close` -- now decides whether a stream runs at all. Without this
        a restart helper reopened the stream *after* `close_if_idle` had
        closed everything for the re-enumeration, so the refresh found a live
        stream and refused; and after `close` had run for a disabled feature,
        which left a microphone open that nothing referenced. The check sits
        under the same lock that sets `_starting`, so a bump lands either
        before it (refused) or after it (the bumper sees `_starting`, waits,
        and closes the stream this open produces).

        The PortAudio guard is taken *before* the gate. The re-enumeration
        holds that guard (`try_refresh_input_devices`), so an open arriving
        during it -- a settings save's retry, a helper's reopen -- waits here
        and then runs its gate against the bumped generation and the fresh
        device list, instead of passing the gate first and opening on the
        list about to be replaced. What the guard is *not* held across is
        the warm stream's close: the device-refresh worker did that for one
        round, and a cold recording start takes this same guard on the Qt
        thread, so the hotkey press froze the UI for the length of a close
        that nothing bounds (see `_refresh_audio_devices_worker`). An open
        that is merely queued for the guard has claimed nothing and is
        invisible to `close_if_idle`; it is `_closed`, checked under the
        lock, that refuses it once `close` has run.
        """
        callback_token = object()

        def stream_callback(indata, frames, time_info, status) -> None:
            self._dispatch(callback_token, indata, frames, time_info, status)

        stream = None
        opened_key = SYSTEM_DEFAULT_INPUT_DEVICE
        buffer_s = AUDIO_INPUT_BUFFER_S
        # Resolved INSIDE the guard, together with the open. A PortAudio
        # index is only valid until the next re-enumeration -- which is
        # what `try_refresh_input_devices` does, under this same lock,
        # from the device-change worker thread. Resolving outside it left
        # two separate critical sections with a gap between them, so a
        # hot-plug arriving in that gap renumbered the devices and the
        # recording opened whatever now sat at the old index: a different
        # microphone, silently, which is precisely what "never silently
        # record from another device" forbids. The lock is an RLock, so
        # widening the section costs nothing but the query itself.
        with portaudio_guard():
            with self._lock:
                if generation is not None and generation != self._generation:
                    return False
                if self._closed:
                    return False
                if self._stream is not None:
                    return True
                if self._starting:
                    return False
                self._starting = True
                self._opening_device_key = None
                generation = self._generation
                default_device_epoch = self._default_device_epoch
            try:
                if self._selected_key_provider is not None:
                    selected = self._selected_key_provider()
                    with self._lock:
                        self._opening_device_key = selected
                device_index: int | None = None
                if self._device_provider is not None:
                    opened_key, device_index = self._device_provider()
                with self._lock:
                    self._opening_device_key = opened_key
                stream, buffer_s = _open_input_stream(
                    sample_rate=self.sample_rate,
                    channels=self.channels,
                    block_size=self.block_size,
                    device_index=device_index,
                    callback=stream_callback,
                    logger=self._logger,
                )
                try:
                    stream.start()
                except Exception:
                    _close_input_stream(
                        stream,
                        logger=self._logger,
                        context="warm microphone stream after start failure",
                        stop_first=False,
                    )
                    stream = None
                    raise
                register_live_stream(stream)
            except (
                AudioSystemUnavailableError,
                InputDeviceNotFoundError,
                NoInputDeviceError,
            ) as exc:
                if self._logger is not None:
                    self._logger.warning("Warm microphone stream not started: %s", exc)
            except Exception:
                if self._logger is not None:
                    self._logger.exception("Failed to start warm microphone stream")
            finally:
                with self._lock:
                    self._starting = False
                    self._opening_device_key = None
                    accepted = stream is not None and generation == self._generation
                    if accepted:
                        self._stream = stream
                        self._opened_device_key = opened_key
                        self._opened_default_device_epoch = default_device_epoch
                        self._retry_dead_stream = False
                        self._stream_callback_token = callback_token
                        self._last_callback_at = None
                        self._buffer_s = buffer_s
                    elif stream is not None:
                        # Superseded by a bump during the open. Retired under
                        # the lock so that a `close_if_idle` waiting on this
                        # open finds it and closes it itself. Closed from
                        # here outside the accounting, it was open and
                        # registered after the waiter had already answered
                        # True: the re-enumeration it went on to run refused,
                        # and `ensure_started` opened a second stream beside
                        # the one still closing.
                        self._retiring.append(stream)
                    # A restart requested mid-open bumped the generation, so
                    # the stream above was discarded; honor the request with
                    # a fresh open that re-resolves the device.
                    # `close_if_idle` and `close` clear the flag when they
                    # bump, because their bump means "no stream until the
                    # caller says so".
                    retry = self._pending_restart and self._consumer is None
                    if retry:
                        self._pending_restart = False
                    retry_generation = self._generation
                    self._idle.notify_all()

        if not accepted and stream is not None:
            self._close_retiring()
        if retry:
            return self.ensure_started(generation=retry_generation)
        if accepted and self._logger is not None:
            self._logger.info(
                "warm_microphone_stream_started sample_rate=%d block_size=%d device=%s",
                self.sample_rate,
                self.block_size,
                opened_key or "default",
            )
        return accepted

    def attach(self, consumer: Callable, expected_device_key: str) -> bool:
        """Route the running stream's audio to ``consumer`` if available."""
        return self.attach_with_timing(consumer, expected_device_key) is not None

    def attach_with_timing(
        self, consumer: Callable, expected_device_key: str
    ) -> _WarmAttachment | None:
        """Attach and snapshot the running stream's timing under one lock.

        ``expected_device_key`` is required, and checked here rather than by
        the caller. A warm stream still open on a different device must not
        serve this recording. `AudioCapture.start`
        used to read `opened_device_key` and then call `attach`, two separate
        acquisitions of this lock with a gap between them; the gap is
        microseconds against a device open that takes milliseconds to seconds,
        so nothing was observed going through it, but the invariant was
        documented as belonging to a function that did not hold it, which is
        exactly the shape a later refactor drops. The system default is
        ``SYSTEM_DEFAULT_INPUT_DEVICE`` (the empty string), which is what both
        `AudioCapture`'s own `device_key` and the warm stream's `opened_key`
        default to -- not ``None``, which only `opened_device_key` reports and
        only while the stream is idle.
        """
        with self._lock:
            if self._stream is None:
                refusal = "opening" if self._starting else "not_running"
            elif self._consumer is not None:
                refusal = "in_use"
            elif self._pending_close:
                refusal = "closing"
            elif self._pending_restart:
                refusal = "restarting"
            elif self._opened_device_key != expected_device_key:
                refusal = "other_device"
            elif _stream_is_active(self._stream) is False:
                refusal = "inactive"
            else:
                # Snapshot before publishing the consumer. Its first block
                # may arrive with audio buffered during the gap, and updating
                # the timestamp with that block would hide the gap from stop.
                anchor = _clock()
                last = self._last_callback_at
                gap = float("inf") if last is None else anchor - last
                timing = _WarmAttachment(anchor, gap, self._buffer_s)
                # This last epoch read commits the attachment. The native
                # callback cannot observe the consumer until we release the
                # stream lock, and a later invalidation preserves it.
                if (
                    expected_device_key == SYSTEM_DEFAULT_INPUT_DEVICE
                    and self._opened_default_device_epoch
                    is not self._default_device_epoch
                ):
                    refusal = "stale_default"
                else:
                    self._consumer = consumer
                    return timing
        # The recording now cold-opens, which on the stacks this stream exists
        # for takes seconds; the log says why the warm stream did not serve it.
        if self._logger is not None:
            self._logger.info("warm_microphone_attach_refused reason=%s", refusal)
        return None

    def invalidate_default_device(self) -> None:
        """Refuse new attachments to a default opened before a device change."""
        # One reference assignment on CPython. MMDevice's notification
        # callback must never wait for the stream lock or its native query.
        self._default_device_epoch = object()

    def stream_is_active(self) -> bool | None:
        """PortAudio's answer whether the running stream still runs."""
        with self._lock:
            # Keep the queried handle from being retired and closed. This
            # checks status only; close itself runs outside the state lock.
            return _stream_is_active(self._stream)

    def detach(self, consumer: Callable) -> None:
        action = None
        restart: Callable[[], None] | None = None
        with self._lock:
            # Bound methods compare equal but are not identical, so use ==.
            if self._consumer == consumer:
                self._consumer = None
                if self._pending_close:
                    self._pending_close = False
                    self._pending_restart = False
                    action = "close"
                elif self._pending_restart:
                    # Under this same hold, not through `request_restart`
                    # after it: released in between, a `close_if_idle` on
                    # the device-refresh thread bumped and closed
                    # everything, and the restart then bumped again on its
                    # own acquisition -- so its helper's reopen carried the
                    # current generation and opened a fresh stream behind
                    # the caller's re-enumeration (forced schedule; 0 hits
                    # in 400 natural trials).
                    self._pending_restart = False
                    restart = self._restart_locked()
        if action == "close":
            self._spawn_or_run(
                self.close, "stt_app_warm_mic_close", fallback=self.close
            )
        elif restart is not None:
            restart()

    def request_restart(self) -> None:
        """Close and reopen with a freshly resolved device.

        A restart waits until ``detach`` if a recording is using the stream.

        The stream being retired stays reachable in `_retiring` until a closer
        has actually closed it. It used to be handed to the helper's closure
        and nowhere else, so a helper thread that could not be started left a
        PortAudio stream open and registered with no reference able to close
        it: `close`, `close_if_idle` and `request_close` all found `_stream`
        None, the microphone stayed open for the process lifetime, and every
        device re-enumeration was refused. Reached through `detach` inside
        `AudioCapture.stop`, the same `RuntimeError` also escaped before the
        recording's chunks were drained, so the whole recording was lost.
        """
        with self._lock:
            restart = self._restart_locked()
        if restart is not None:
            restart()

    def recover_inactive_stream(self, *, cold_succeeded: bool = False) -> None:
        """Recover a dead stream, retrying a failed reopen after a cold stop."""
        with self._lock:
            if (
                self._closed
                or self._starting
                or self._retiring
                or self._closes_in_flight
            ):
                return
            if self._stream is None:
                if not (cold_succeeded and self._retry_dead_stream):
                    return
            elif _stream_is_active(self._stream) is not False:
                return
            self._retry_dead_stream = True
            restart = self._restart_locked()
        if restart is not None:
            restart()

    def _restart_locked(self) -> Callable[[], None] | None:
        """The restart's bookkeeping; the caller holds `_lock`.

        Returns the helper spawn to run *outside* the lock, or None when the
        restart was deferred (a consumer is attached, a close is pending) or
        handed to the open in flight through `_pending_restart`.
        """
        if self._pending_close:
            return None
        if self._consumer is not None:
            self._pending_restart = True
            return None
        self._generation += 1
        generation = self._generation
        self._retire_stream_locked()
        if self._starting:
            # The in-flight open observes the generation bump, discards
            # its stream, and retries via the pending flag.
            self._pending_restart = True
            return None
        return lambda: self._spawn_or_run(
            lambda: self._close_and_reopen(generation),
            "stt_app_warm_mic_restart",
            fallback=self._close_retiring,
        )

    def _retire_stream_locked(self) -> None:
        if self._stream is not None:
            self._retiring.append(self._stream)
        self._stream = None
        self._opened_device_key = None
        self._stream_callback_token = None
        self._last_callback_at = None

    def request_close(self) -> None:
        """Close, deferred until an attached recording finishes."""
        with self._lock:
            self._pending_restart = False
            if self._consumer is not None:
                self._pending_close = True
                return
        self._spawn_or_run(self.close, "stt_app_warm_mic_close", fallback=self.close)

    def close_if_idle(self) -> bool:
        """Synchronous close unless a consumer is attached.

        Used before PortAudio re-enumeration, which must not run while this
        stream is open and must not race a recording that is using it. Only
        an attached consumer answers False at once; *another thread's* open
        or close in flight is waited for, and the stream is then closed here,
        because the caller reads True as "the registry is clear" and acts on
        it immediately:

        - An open holds `portaudio_guard()` across construct/start/register,
          so a refresh begun on the strength of a True blocks on that lock,
          then finds the stream registered while it waited and refuses.
          Reproduced with a stubbed `sd.InputStream` whose `start()` blocks:
          `_starting` True, `_stream` None, and the old `close_if_idle()`
          answered True.
        - `request_restart`, `request_close` and a deferred `detach` hand the
          stream to a helper thread, which closes it *outside* the lock. With
          `_stream` already None this method answered True while that close
          was still running, `try_refresh_input_devices` found the stream
          still registered and refused, and a refused refresh is only retried
          on the next recording stop or abort -- so a hot-plugged or newly
          defaulted microphone stayed invisible until the user recorded once
          or pressed Refresh. Routine rather than exotic: a recording stop
          runs `detach` and then arms exactly this refresh.

        `_CLOSE_WAIT_S` bounds one such wait and nothing else: the closes
        this call makes itself run synchronously to completion outside the
        budget, so a PortAudio stack that takes minutes to close a stream
        keeps this call for that long and then answers True (measured with a
        2.4 s close against a 0.6 s budget: True after 2.41 s, no busy log).
        Bounding them too would mean returning True with a stream still
        closing, which is the answer this method exists to avoid. And each
        own close re-arms the budget: taken once at entry, a 1.2 s own close
        against a 0.6 s budget left nothing for the wait that followed, so
        an open in flight that finished 0.3 s later was not waited for at
        all -- this answered False, the refresh worker deferred the
        re-enumeration, and the log blamed a stack that had in fact
        finished its close.

        The generation is bumped *before* the wait, not after it: a restart
        helper that finishes its close while this waits reaches its reopen on
        its own lock acquisition, and the notify does not hand this thread
        the lock first (measured: the helper reopened, this method then waited
        for that open and closed the new stream, and the test timed out
        inside the second close). Bumped first, the helper's reopen is
        refused whichever thread wins (see `ensure_started`) -- and a
        restart requested between the bump and the loop reopens with the
        bumped generation, which the loop then finds and closes before
        answering (forced schedule: the helper's reopen returned True, no
        stream registered at the answer). A wait that
        runs out answers False and logs; the caller then defers the refresh
        as it does for an attached consumer -- and because the bump already
        cancelled the helper's reopen, the stream stays closed until that
        deferred refresh runs and reopens it, which is the honest state for
        an audio stack that has not finished a close in ten seconds.

        Its own closes go through `_close_retiring`, i.e. are counted in
        `_closes_in_flight`, and it answers True only once nothing is in
        flight *after* they are done. Closed outside the accounting, a
        second `close_if_idle` found nothing to wait for and answered True
        while the first was still inside `stream.close()` (measured:
        `live_stream_count() -> 1`, the re-enumeration refused). The
        controller cannot produce that pair any more -- its two routes
        serialize on `_audio_device_refresh_lock` -- but a helper thread's
        `_close_retiring` has the same shape. The loop re-reads `_stream`
        after every
        close it performs, so an open that lands *during* the close -- the
        guard is free then -- is retired before this answers True. What it
        cannot cover is the gap between its answer and the caller's
        re-enumeration taking the guard; the caller closes a stream
        registered there and re-enumerates once more.
        """
        # Armed when a wait begins and re-armed after every close this call
        # performs itself -- not after a pass in which a helper took the
        # retired stream first, which is another thread's work and inside
        # the budget -- so the budget bounds one wait for another thread's
        # work and never the own closes (see the docstring).
        deadline: float | None = None
        own_closes = 0
        with self._lock:
            if self._consumer is not None:
                return False
            self._generation += 1
            # A restart requested during the open in flight would otherwise
            # be honoured by that open's retry, which reads the generation
            # *after* this bump and therefore passes the check -- a fresh
            # stream opened behind the caller's re-enumeration, which the
            # bump exists to make impossible. The deferred refresh reopens.
            self._pending_restart = False
            self._retry_dead_stream = False
        while True:
            with self._idle:
                if self._consumer is not None:
                    return False
                if own_closes >= self._MAX_OWN_CLOSES and (
                    self._stream is not None
                    or self._retiring
                    or self._starting
                    or self._closes_in_flight
                ):
                    if self._logger is not None:
                        self._logger.warning(
                            "warm_microphone_stream_busy restarts_after_close=%d; "
                            "device re-enumeration deferred",
                            own_closes,
                        )
                    return False
                self._retire_stream_locked()
                if not self._retiring:
                    if not self._starting and not self._closes_in_flight:
                        return True
                    if deadline is None:
                        deadline = time.monotonic() + self._CLOSE_WAIT_S
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        if self._logger is not None:
                            self._logger.warning(
                                "warm_microphone_stream_busy opening=%s "
                                "closes_in_flight=%d; device re-enumeration "
                                "deferred",
                                self._starting,
                                self._closes_in_flight,
                            )
                        return False
                    self._idle.wait(remaining)
                    continue
            closed = self._close_retiring()
            if closed:
                own_closes += closed
                deadline = None

    def close(self) -> None:
        """Close for good; no open passes the gate afterwards.

        Every caller has dropped its reference by the time this runs, so a
        later open -- one parked behind the PortAudio guard while this ran,
        in particular -- would leave a stream registered that nothing can
        close (measured: one live stream after `shutdown()`, and every
        re-enumeration refused for the rest of the session).
        """
        with self._lock:
            self._closed = True
            self._generation += 1
            self._retire_stream_locked()
            self._consumer = None
            self._pending_restart = False
            self._pending_close = False
        self._close_retiring()
        # A helper's close in flight is not in `_retiring` any more; waiting
        # for it keeps the live-stream registry clear when this returns.
        with self._idle:
            if (
                not self._idle.wait_for(
                    lambda: not self._closes_in_flight, timeout=self._CLOSE_JOIN_S
                )
                and self._logger is not None
            ):
                self._logger.warning(
                    "warm_microphone_stream_close_unfinished closes_in_flight=%d",
                    self._closes_in_flight,
                )

    def _close_and_reopen(self, generation: int) -> None:
        self._close_retiring()
        self.ensure_started(generation=generation)

    def _close_retiring(self) -> int:
        """Close every retired stream, one at a time, outside the lock.

        Whoever gets to a retired stream first closes it -- a helper, `close`,
        or `close_if_idle` -- and `close_if_idle` waits for the ones a helper
        has already taken, which is what `_closes_in_flight` counts. Returns
        how many this call closed: `close_if_idle` re-arms its budget after
        an own close and not after a pass in which a helper got there first.
        """
        closed = 0
        while True:
            with self._lock:
                if not self._retiring:
                    return closed
                stream = self._retiring.pop(0)
                self._closes_in_flight += 1
                closed += 1
            try:
                _close_input_stream(
                    stream,
                    logger=self._logger,
                    context="retired warm microphone stream",
                )
            finally:
                with self._idle:
                    self._closes_in_flight -= 1
                    self._idle.notify_all()

    def _spawn_or_run(
        self,
        target: Callable[[], None],
        name: str,
        *,
        fallback: Callable[[], None],
    ) -> None:
        """Run ``target`` on a helper thread, or ``fallback`` right here.

        `Thread.start` raises when the interpreter cannot create another
        thread. The stream involved must be closed either way, and the
        fallback does that on the calling thread -- slower than the helper
        would have been, but bounded, logged, and never a leaked microphone.
        No reopen is attempted then: an open on the calling thread is what
        the helper exists to avoid, and the next recording cold-opens.
        """
        try:
            self._spawn(target, name)
        except Exception:
            if self._logger is not None:
                self._logger.exception(
                    "Could not start %s; running its close on the calling thread",
                    name,
                )
            fallback()

    @staticmethod
    def _spawn(target: Callable[[], None], name: str) -> None:
        threading.Thread(target=target, name=name, daemon=True).start()

    def _dispatch(
        self, callback_token: object, indata, frames, time_info, status
    ) -> None:
        try:
            with self._lock:
                if callback_token is not self._stream_callback_token:
                    return
                self._last_callback_at = _clock()
                consumer = self._consumer
            # The consumer takes the capture lock, which its stop already
            # holds when asking the warm stream whether it runs.
            if consumer is not None:
                consumer(indata, frames, time_info, status)
        except Exception:
            if self._logger is not None:
                self._logger.exception("Warm microphone callback failed")


class AudioCapture:
    def __init__(
        self,
        sample_rate: int = AUDIO_SAMPLE_RATE,
        channels: int = AUDIO_CHANNELS,
        block_duration_ms: int = AUDIO_BLOCK_DURATION_MS,
        vad: EnergyVad | None = None,
        auto_stop_callback=None,
        chunk_callback: Callable[[bytes], None] | None = None,
        logger: logging.Logger | None = None,
        warm_stream: WarmMicrophoneStream | None = None,
        device_key: str = SYSTEM_DEFAULT_INPUT_DEVICE,
        device_resolver: Callable[[], int | None] | None = None,
        first_audio_callback: Callable[[], None] | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.channels = channels
        self.block_size = int(sample_rate * block_duration_ms / 1000)
        self.vad = vad
        self.auto_stop_callback = auto_stop_callback
        self.chunk_callback = chunk_callback
        # Called on the PortAudio thread with the first block of each
        # capture: the controller invites speech only once the microphone
        # has delivered (`is_delivering_audio`).
        self.first_audio_callback = first_audio_callback
        self._logger = logger
        self._warm_stream = warm_stream
        self._device_key = device_key
        self._device_resolver = device_resolver

        self._stream = None
        self._warm_attached = False
        self._lock = threading.Lock()
        self._chunks: list[np.ndarray] = []
        self._auto_stop_fired = False
        self._callback_failed = False
        self._capture_generation = 0
        self._accepting_audio = False
        self._active_callback: Callable | None = None
        self._callback_count = 0
        # Notified for every block taken; `stop` waits on it for a backlog.
        self._audio_arrived = threading.Condition(self._lock)
        self._timing = _CaptureTiming(sample_rate)
        # Set only while `stop` waits for a backlog: the audio the wall clock
        # owed at the stop, and the frames that reach the stop -- that minus
        # the settled deficit, recomputed as blocks arrive. Blocks past it
        # were captured after the stop and are not kept.
        self._drain_owed_s: float | None = None
        self._drain_cutoff_frames: int | None = None
        self._status_logged = False

    @property
    def is_recording(self) -> bool:
        return self._stream is not None or self._warm_attached

    @property
    def callback_count(self) -> int:
        with self._lock:
            return self._callback_count

    @property
    def has_received_audio(self) -> bool:
        return self.callback_count > 0

    @property
    def is_delivering_audio(self) -> bool:
        """Whether the microphone is known to deliver for this capture.

        A block has arrived, or the warm stream it attached to had called
        back within `AUDIO_STEADY_MAX_GAP_BLOCKS` block lengths before the
        attach, so its next block is this recording's. `start()` returning
        is no proof: a cold stream's first block came 103-175 ms later on
        HomeBase (2026-10-23), a device that starts late or a starved
        callback thread sends nothing for seconds, and a warm stream silent
        at the attach is stalled or dead. The overlay says "Speak now" only
        once this holds (owner report 2026-10-23: first words missing while
        he believed the overlay was green).
        """
        with self._lock:
            if self._callback_count > 0:
                return True
            gap_s = self._timing.warm_attach_gap_s
        block_s = self.block_size / self.sample_rate
        return gap_s is not None and gap_s <= AUDIO_STEADY_MAX_GAP_BLOCKS * block_s

    def health(self) -> CaptureHealth:
        """Whether the microphone still delivers, and whether it delivers
        signal; read by the controller's health poll on the Qt thread (one
        short hold of the capture's lock)."""
        with self._lock:
            timing = self._timing
            silent_s = (
                None
                if timing.last_block_at is None
                else max(0.0, _clock() - timing.last_block_at)
            )
            no_signal_s = timing.frames_without_signal / timing.sample_rate
            signal_seen = timing.signal_seen
        return CaptureHealth(
            silent_s=silent_s, no_signal_s=no_signal_s, signal_seen=signal_seen
        )

    @property
    def uses_warm_stream(self) -> bool:
        return self._warm_attached

    def stream_is_active(self) -> bool | None:
        """PortAudio's answer whether this capture's stream still runs.

        None when it cannot say (no stream, or a stream without the flag).
        The first-callback watchdog aborts at once only on False: a stream
        PortAudio still runs is starved, not dead, and its audio is buffered.
        """
        if self._warm_attached and self._warm_stream is not None:
            return self._warm_stream.stream_is_active()
        return _stream_is_active(self._stream)

    def start(self) -> None:
        if self._stream is not None or self._warm_attached:
            return

        with self._lock:
            self._capture_generation += 1
            generation = self._capture_generation
            self._chunks = []
            self._auto_stop_fired = False
            self._accepting_audio = True
            self._callback_count = 0
            # Once per capture, not once per object.
            self._callback_failed = False
            self._status_logged = False
            self._drain_owed_s = None
            self._drain_cutoff_frames = None
            self._timing = _CaptureTiming(self.sample_rate)

        def session_callback(indata, frames, time_info, status) -> None:
            self._on_audio_for_generation(
                generation,
                indata,
                frames,
                time_info,
                status,
            )

        self._active_callback = session_callback
        if self.vad is not None:
            self.vad.reset()

        warm = self._warm_stream
        if (
            warm is not None
            and warm.sample_rate == self.sample_rate
            and warm.block_size == self.block_size
        ):
            # The attach checks the device under the lock that publishes
            # the stream. Hold the capture lock until the timing is set so
            # that the first block is accounted against that snapshot.
            with self._lock:
                if generation == self._capture_generation:
                    attachment = warm.attach_with_timing(
                        session_callback, self._device_key
                    )
                    if attachment is not None:
                        self._timing.anchor = attachment.anchor
                        self._timing.buffer_s = attachment.buffer_s
                        self._timing.warm_attach_gap_s = attachment.callback_gap_s
                        self._warm_attached = True
                        return

        try:
            # Resolved INSIDE the guard, together with the open. A PortAudio
            # index is only valid until the next re-enumeration -- which is
            # what `try_refresh_input_devices` does, under this same lock,
            # from the device-change worker thread. Resolving outside it left
            # two separate critical sections with a gap between them, so a
            # hot-plug arriving in that gap renumbered the devices and the
            # recording opened whatever now sat at the old index: a different
            # microphone, silently, which is precisely what "never silently
            # record from another device" forbids. The lock is an RLock, so
            # widening the section costs nothing but the query itself.
            with portaudio_guard():
                device_index: int | None = None
                if self._device_resolver is not None:
                    device_index = self._device_resolver()
                stream, buffer_s = _open_input_stream(
                    sample_rate=self.sample_rate,
                    channels=self.channels,
                    block_size=self.block_size,
                    device_index=device_index,
                    callback=session_callback,
                    logger=self._logger,
                )
                try:
                    stream.start()
                except Exception:
                    # ``InputStream`` may have opened the device during
                    # construction; close it so PortAudio does not keep the
                    # device handle alive when ``start()`` fails.
                    _close_input_stream(
                        stream,
                        logger=self._logger,
                        context="audio stream after start failure",
                        stop_first=False,
                    )
                    raise
                register_live_stream(stream)
            # After `start()` returned, which on a hooked audio stack takes
            # seconds that were never captured: anchored before it, a slow
            # start would read as a backlog `stop` then waits for in vain.
            started_at = _clock()
            with self._lock:
                if generation == self._capture_generation:
                    self._timing.anchor = started_at
                    self._timing.buffer_s = buffer_s
            self._stream = stream
        except (
            AudioSystemUnavailableError,
            InputDeviceNotFoundError,
            NoInputDeviceError,
        ) as exc:
            with self._lock:
                if generation == self._capture_generation:
                    self._accepting_audio = False
                    self._active_callback = None
            raise AudioCaptureError(
                str(exc),
                audio_system_unavailable=isinstance(exc, AudioSystemUnavailableError),
            ) from exc
        except Exception as exc:
            with self._lock:
                if generation == self._capture_generation:
                    self._accepting_audio = False
                    self._active_callback = None
            raise AudioCaptureError(
                f"Failed to start microphone capture: {exc}"
            ) from exc
        finally:
            if self._stream is None and warm is not None:
                warm.recover_inactive_stream()

    def backlog_wait_expected(self) -> bool:
        """Whether `stop()` would wait for a backlog if called now.

        The wait holds the caller -- the Qt thread -- for seconds, so the
        controller says so on the overlay before it starts.
        """
        with self._lock:
            timing = self._timing
            if timing.anchor is None or timing.reported or not self._accepting_audio:
                return False
            return self._drain_budget_locked(_clock() - timing.anchor) is not None

    def stop(self, *, drain: bool = True) -> bytes:
        """End the capture and return its audio as WAV bytes.

        `drain` waits for a backlog a starved callback thread still owes
        (`_drain_backlog_locked`), holding the caller -- the Qt thread -- up
        to the first-callback hard limit. Only the user's stop asks for it; a
        cancel, an abort or a quit keeps what arrived without waiting.
        """
        with self._lock:
            timing = self._timing
            wall_s = None
            if timing.anchor is not None and not timing.reported:
                # Reported once per started capture, not again by a second stop.
                timing.reported = True
                wall_s = _clock() - timing.anchor
                timing.close_marks(wall_s)
                if drain and self._accepting_audio:
                    self._drain_backlog_locked(wall_s)
            self._accepting_audio = False
            self._capture_generation += 1
            active_callback = self._active_callback
            self._active_callback = None
        if wall_s is not None and self._logger is not None:
            timing.log(self._logger, warm=self._warm_attached, wall_s=wall_s)
        stream = self._stream
        self._stream = None
        if self._warm_attached:
            self._warm_attached = False
            # Only detach; the shared warm stream keeps running for the
            # next recording.
            if self._warm_stream is not None and active_callback is not None:
                self._warm_stream.detach(active_callback)

        if stream is not None:
            _close_input_stream(
                stream,
                logger=self._logger,
                context="audio capture stream",
            )
            warm = self._warm_stream
            if warm is not None:
                # The cold capture was able to open. Try the warm stream
                # again if it died, after the cold recording releases it.
                warm.recover_inactive_stream(cold_succeeded=True)

        return self.take_buffered_wav()

    def seal_for_shutdown(self) -> None:
        """Stop accepting blocks without stopping or releasing native handles."""
        with self._lock:
            self._accepting_audio = False

    def take_buffered_wav(self) -> bytes:
        """Take the recorded audio after sealing or stopping the capture."""
        with self._lock:
            if not self._chunks:
                return b""
            audio = np.concatenate(self._chunks)
            self._chunks = []
        return self._to_wav_bytes(audio)

    def _drain_backlog_locked(self, wall_s: float) -> None:
        """Wait for audio a starved callback thread still owes; holds `_lock`.

        Stopping the stream discards what PortAudio has buffered but not yet
        delivered -- measured on HomeBase (2026-10-10): a stop requested 2 s
        into a recording, during a 3 s stall of the callback, kept 1.1 s;
        waiting for the backlog first kept 4.1-4.3 s. So when the audio owed
        exceeds the settled deficit by more than a healthy stream ever does
        (see `AUDIO_BACKLOG_TOLERANCE_S`), this waits until the audio reaches
        the moment of the stop within one block, at most
        `AUDIO_STOP_DRAIN_MAX_S` -- longer, up to the first-callback hard
        limit, while blocks keep coming. (Waiting only until it is back within the
        tolerance left 0.47 s of a real 4 s stall uncollected.) Blocks past
        that moment were spoken after the stop and are not kept.
        There is no "nothing arrived for a while" exit: a starved thread
        delivers nothing for seconds and then everything (the 4 s stall in
        the measurement above), so silence says nothing until PortAudio says
        the stream stopped.

        A capture that received nothing yet is waited for only while the
        first-callback watchdog would still wait -- PortAudio reports the
        stream running and the hard limit has not passed -- and then until
        that limit, because a stall at the start can outlast the 3 s
        (review F1: a 4-10 s start stall and a 3.5 s dictation kept nothing,
        the burst came after the stream was closed). A stream that cannot say
        it runs, or is past the hard limit, is dead, and the watchdog's abort
        stops exactly those. Never on a stream PortAudio reports stopped, nor
        on a healthy stream, whose stop is therefore unchanged.

        The frame count alone cannot place the stop moment once audio was
        lost for good (a stall longer than the buffer, a driver that refused
        it, WASAPI dropping without a flag): the audio then stays behind the
        wall clock while the stream runs in real time again, and the count
        let every stop wait the full 3 s and keep about 3 s said after it
        (review F2, measured on the real MME microphone). The settled
        deficit -- measured over a steady second of real-time arrivals and
        taken only with evidence of a loss (`_CaptureTiming._settle`) -- is
        that loss: only the deficit beyond it is waited for, and the stop
        moment is the audio owed minus it. A single gap decides nothing:
        deciding on one block-length gap ended the wait in the middle of a
        burst slowed down by load (review round 2: 1.1-1.7 of 3.0 s kept).
        When the deficit settles during the wait, the blocks the wait took
        past the new stop moment are dropped again.
        """
        budget_s = self._drain_budget_locked(wall_s)
        if budget_s is None:
            return
        timing = self._timing
        frames_before = timing.frames
        # Review F3: a warm burst also carries the audio from before the
        # attach, so the audio owed up to the stop includes it; counted from
        # the attach alone, the last seconds before the stop were refused.
        self._drain_owed_s = wall_s + timing.pre_attach_s()
        self._drain_cutoff_frames = self._drain_cutoff_locked()
        started = time.monotonic()
        deadline = started + budget_s
        hard_deadline = started + _first_callback_hard_limit_s()
        block_s = self.block_size / self.sample_rate
        # (monotonic time, frames received) samples of the last second, and
        # when the wait last saw a block arrive.
        progress: deque[tuple[float, int]] = deque([(started, timing.frames)])
        last_arrival: float | None = None
        try:
            while timing.frames < self._drain_cutoff_frames - self.block_size:
                now = time.monotonic()
                if now >= deadline and (
                    self._still_catching_up(progress, now)
                    or (
                        last_arrival is not None
                        and now - last_arrival <= AUDIO_STEADY_MAX_GAP_BLOCKS * block_s
                    )
                ):
                    # Review round 2 P3: blocks still come, so the backlog
                    # is still arriving -- under contention MME drained a
                    # burst at about twice real time, and under CPU load plus
                    # a busy Python thread it first sent seconds at only real
                    # time. And blocks of a loss not yet settled must reach
                    # the steady second that settles it: ended at 3 s, a stop
                    # inside a stall kept 0.8 s said after it (real MME
                    # microphone, 0.01 s buffer, 2026-10-10).
                    deadline = min(now + _DRAIN_ACTIVE_CHECK_S, hard_deadline)
                remaining = deadline - now
                if remaining <= 0 or self.stream_is_active() is False:
                    break
                self._audio_arrived.wait(min(remaining, _DRAIN_ACTIVE_CHECK_S))
                woke = time.monotonic()
                if timing.frames != progress[-1][1]:
                    last_arrival = woke
                progress.append((woke, timing.frames))
        finally:
            keep = max(frames_before, self._drain_cutoff_frames)
            self._drain_owed_s = None
            self._drain_cutoff_frames = None
            received = timing.frames - frames_before
            self._keep_first_frames_locked(keep)
            timing.drain_s = time.monotonic() - started
            timing.drain_frames = min(received, timing.frames - frames_before)

    def _drain_budget_locked(self, wall_s: float) -> float | None:
        """How long a stop at `wall_s` waits for a backlog at first; None when
        it owes none (`_drain_backlog_locked` says when). Holds `_lock`."""
        timing = self._timing
        hard_limit_s = _first_callback_hard_limit_s()
        if timing.blocks == 0:
            if wall_s >= hard_limit_s or self.stream_is_active() is not True:
                return None
            return hard_limit_s - wall_s
        if timing.backlog_s(wall_s) <= timing.backlog_tolerance_s(wall_s):
            return None
        if self.stream_is_active() is True and timing.last_block_at is not None:
            # Review round 3 F2: a stall that outlasts the budget delivers
            # after it, and the extensions in the wait need arriving blocks
            # -- a 10 s stall from 1 s in, stop at 4 s, kept 1.0 of 4.0 s
            # (real MME and WASAPI microphone). A stream PortAudio still runs
            # is waited for up to the hard limit counted from the stall's
            # start, as one that never delivered is from its own start.
            stalled_s = _clock() - timing.last_block_at
            return max(AUDIO_STOP_DRAIN_MAX_S, hard_limit_s - stalled_s)
        return AUDIO_STOP_DRAIN_MAX_S

    def _still_catching_up(
        self, progress: deque[tuple[float, int]], now: float
    ) -> bool:
        """Whether the audio of the last second arrived faster than real time.

        Drops the samples older than that window from `progress`, keeping
        the newest one before it as the window's start.
        """
        window_start = now - AUDIO_STOP_DRAIN_PACE_WINDOW_S
        while len(progress) > 1 and progress[1][0] <= window_start:
            progress.popleft()
        since, frames_then = progress[0]
        elapsed = now - since
        gained_s = (self._timing.frames - frames_then) / self.sample_rate
        return elapsed > 0 and gained_s > AUDIO_STOP_DRAIN_CATCH_UP_RATE * elapsed

    def _drain_cutoff_locked(self) -> int:
        """The frames that reach the stop moment, while `stop` waits."""
        owed_s = self._drain_owed_s or 0.0
        return int((owed_s - self._timing.settled_deficit_s) * self.sample_rate)

    def _keep_first_frames_locked(self, keep: int) -> None:
        """Drops the frames past `keep`; holds `_lock`."""
        excess = self._timing.frames - keep
        while excess > 0 and self._chunks:
            last = self._chunks[-1]
            if last.size <= excess:
                self._chunks.pop()
                excess -= last.size
            else:
                self._chunks[-1] = last[: last.size - excess]
                excess = 0
        self._timing.frames = min(self._timing.frames, keep)

    def save_wav(self, output_path: Path, wav_bytes: bytes) -> None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(output_path, wav_bytes)

    def _on_audio(self, indata, frames, _time, status) -> None:
        """Process an unscoped callback, retained for direct callers and tests."""
        self._process_audio(indata, frames, status, generation=None)

    def _on_audio_for_generation(
        self,
        generation: int,
        indata,
        frames,
        _time,
        status,
    ) -> None:
        self._process_audio(indata, frames, status, generation=generation)

    def _process_audio(self, indata, frames, status, *, generation: int | None) -> None:
        # sounddevice's callback wrapper catches only CallbackStop/CallbackAbort;
        # any other exception reaches the cffi callback built with
        # `error=paAbort`, which ends the stream at once -- a cold-stream
        # recording then goes silently deaf, with the traceback on a stderr
        # a windowed build does not have. Logged once, because this runs for
        # every block.
        try:
            self._process_audio_unguarded(indata, frames, status, generation=generation)
        except Exception:
            if self._callback_failed:
                return
            self._callback_failed = True
            if self._logger is not None:
                self._logger.exception(
                    "Audio callback failed; later failures are not logged"
                )

    def _process_audio_unguarded(
        self, indata, frames, status, *, generation: int | None
    ) -> None:
        now = _clock()
        data = np.asarray(indata, dtype=np.float32)
        if data.ndim == 2 and data.shape[1] > 1:
            mono = np.mean(data, axis=1)
        else:
            mono = data.reshape(-1)

        first_block = False
        try:
            with self._lock:
                if generation is not None and (
                    not self._accepting_audio or generation != self._capture_generation
                ):
                    return
                cutoff = self._drain_cutoff_frames
                if cutoff is not None and self._timing.frames >= cutoff:
                    return
                # The first flag of a recording is logged; the rest are counted
                # in `audio_capture_stats`. A log write per block runs on the
                # PortAudio thread, which an overflow says is behind already.
                if status and not self._status_logged and self._logger is not None:
                    self._status_logged = True
                    self._logger.warning(
                        "Audio stream status: %s (later flags of this recording "
                        "are counted in the stop's capture stats)",
                        status,
                    )
                energy = float(np.dot(mono, mono))
                signal_energy = energy
                if not math.isfinite(energy):
                    # Keep the block's invalid diagnostic and replace invalid
                    # samples before VAD, streaming, and WAV encoding.
                    mono = np.nan_to_num(mono, nan=0.0, posinf=0.0, neginf=0.0)
                    signal_energy = float(np.dot(mono, mono))
                self._timing.record_block(now, mono.size, status, energy, signal_energy)
                if self._drain_owed_s is not None:
                    # The deficit may have settled with this block.
                    self._drain_cutoff_frames = self._drain_cutoff_locked()
                self._chunks.append(np.copy(mono))
                self._callback_count += 1
                self._audio_arrived.notify_all()
                first_block = self._callback_count == 1
                if self.chunk_callback is not None:
                    try:
                        self.chunk_callback(self._to_pcm16_bytes(mono))
                    except Exception:
                        if self._logger is not None:
                            self._logger.exception("Streaming chunk callback failed")

                if self.vad is None:
                    return

                decision = self.vad.process_chunk(mono)
                if (
                    decision.should_stop
                    and self.auto_stop_callback is not None
                    and not self._auto_stop_fired
                ):
                    self._auto_stop_fired = True
                    try:
                        threading.Thread(
                            target=self.auto_stop_callback,
                            name="stt_app_vad_auto_stop",
                            daemon=True,
                        ).start()
                    except (RuntimeError, MemoryError):
                        # Latched *after* the thread exists: a start that fails
                        # used to leave the flag set, so auto-stop was silently
                        # off for the rest of the recording. The next block
                        # tries again; the guard above logs the failure once.
                        self._auto_stop_fired = False
                        raise
        finally:
            # Outside `_lock`: the controller's callback emits a Qt signal,
            # and a slot connected directly -- an emit on the receiver's
            # own thread -- would read `is_delivering_audio` and deadlock on
            # the lock this thread holds. In `finally`, so a VAD failure
            # raised above cannot swallow the one announcement.
            if first_block and self.first_audio_callback is not None:
                try:
                    self.first_audio_callback()
                except Exception:
                    if self._logger is not None:
                        self._logger.exception("First audio callback failed")

    def _to_wav_bytes(self, audio: np.ndarray) -> bytes:
        pcm = self._to_pcm16_array(audio)

        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(self.sample_rate)
            wav_file.writeframes(pcm.tobytes())

        return buffer.getvalue()

    def _to_pcm16_array(self, audio: np.ndarray) -> np.ndarray:
        # The capture callback already replaces non-finite input with zero.
        clipped = np.clip(audio, -1.0, 1.0)
        return (clipped * 32767.0).astype(np.int16)

    def _to_pcm16_bytes(self, audio: np.ndarray) -> bytes:
        return self._to_pcm16_array(audio).tobytes()
