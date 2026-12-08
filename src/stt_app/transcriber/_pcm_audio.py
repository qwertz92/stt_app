"""PCM helpers shared by the transcribers.

The splitter that cuts a long recording into consecutive windows at quiet
points (Granite CTC's passes, and the parts a remote batch provider is sent,
`_audio_parts`) and the 16-bit mono WAV encoder. Resampling is not here: every
import format goes through PyAV's resampler (`_audio_decode`).
"""

from __future__ import annotations

import io
import wave

import numpy as np

from ..config import AUDIO_SAMPLE_RATE

# How far back from the end of a window the split point is looked for. The cut
# is the quietest frame in that stretch, because consecutive windows share no
# audio and a cut inside a word loses it.
_SPLIT_SEARCH_SECONDS = 15.0
# 20 ms at the 16 kHz the app records and the local models are fed; an
# imported WAV at another rate is searched in frames of the same sample count.
_SPLIT_FRAME_SAMPLES = 320


def _quietest_cut(
    samples: np.ndarray,
    start: int,
    limit: int,
    search_samples: int,
) -> int:
    """Index of the quietest frame in the last stretch before `limit`.

    Always strictly between `start` and `limit`, so the caller makes progress
    and no window exceeds its bound. Falls back to `limit` when the searched
    stretch does not hold a whole frame.
    """
    search_start = max(start + _SPLIT_FRAME_SAMPLES, limit - search_samples)
    usable = (limit - search_start) // _SPLIT_FRAME_SAMPLES * _SPLIT_FRAME_SAMPLES
    if usable < _SPLIT_FRAME_SAMPLES:
        return limit
    region = samples[search_start : search_start + usable]
    energies = (region.reshape(-1, _SPLIT_FRAME_SAMPLES) ** 2).mean(axis=1)
    return search_start + int(energies.argmin()) * _SPLIT_FRAME_SAMPLES


def split_into_passes(
    samples: np.ndarray,
    sample_rate: int = AUDIO_SAMPLE_RATE,
    *,
    max_seconds: float | None = None,
    max_samples: int | None = None,
    search_seconds: float = _SPLIT_SEARCH_SECONDS,
) -> list[np.ndarray]:
    """Cut a waveform into consecutive windows of at most `max_seconds`, or of
    at most `max_samples` samples -- exactly one of the two is given.

    The windows concatenate back to the input exactly -- nothing is dropped and
    nothing overlaps -- and a recording at or below the bound is returned
    unsplit. The bound is the caller's own (a memory limit for Granite CTC, a
    request limit for a remote provider). `max_samples` is for a bound that is
    a sample count to begin with, such as a byte cap: sent through seconds,
    `int(n / rate * rate)` comes back as `n - 1` for some counts (11,829 of
    200,000 random counts at seven common rates). `search_seconds` is an
    argument so a test can drive the split on a short signal.
    """
    if max_samples is None:
        if max_seconds is None:
            raise ValueError("split_into_passes needs max_seconds or max_samples")
        max_samples = int(max_seconds * sample_rate)
    elif max_seconds is not None:
        raise ValueError("split_into_passes takes max_seconds or max_samples, not both")
    search_samples = max(_SPLIT_FRAME_SAMPLES, int(search_seconds * sample_rate))
    # At most half the bound. A search as long as the bound reaches back to
    # the window's own start, so a pause at the start of a window was its
    # quietest frame and the window was cut 20 ms in, again and again: a 25 s
    # recording with a 2 s pause at its start became 103 windows at a 10 s
    # bound, 99 of them 20 ms long. Granite's 180 s passes and every remote
    # bound (180 s and up) are far above twice the 15 s search, so this
    # changes nothing for them.
    search_samples = min(search_samples, max_samples // 2)
    if max_samples < _SPLIT_FRAME_SAMPLES or samples.size <= max_samples:
        return [samples]

    windows: list[np.ndarray] = []
    start = 0
    while samples.size - start > max_samples:
        cut = _quietest_cut(samples, start, start + max_samples, search_samples)
        windows.append(samples[start:cut])
        start = cut
    windows.append(samples[start:])
    return windows


def pcm16_wav_bytes(pcm: bytes, sample_rate: int) -> bytes:
    """Wrap mono 16-bit little-endian PCM in a WAV header."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buffer.getvalue()
