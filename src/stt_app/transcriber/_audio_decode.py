"""Decode the local audio containers offered by Import Audio and Benchmark."""

from __future__ import annotations

import io
import wave
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from ..config import AUDIO_SAMPLE_RATE
from ._pcm_audio import pcm16_wav_bytes
from .base import TranscriptionError

if TYPE_CHECKING:
    import av

# FFmpeg's demuxer name is `mov` for M4A and `ogg` for Ogg/Opus.
_FORMATS = "wav,mp3,mov,flac,ogg,matroska,webm"
# The existing Node reader takes PCM or IEEE float in a little-endian RIFF WAV.
_RIFF_PCM_CODECS = frozenset(
    {"pcm_u8", "pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le", "pcm_f64le"}
)
# The lowest source rate accepted. 8 kHz is telephony's rate: the lowest speech
# is recorded at, and the lowest the onnx-asr runtime accepts as well, so this
# refuses no file a recorder writes. A header below it is damage (measured on
# 2026-09-19 with the former linear resampler, a 3 KB WAV declaring 1 Hz became
# 25.6 million samples, 1,600 s of "audio").
_MIN_SOURCE_SAMPLE_RATE_HZ = 8_000
# Size limits for decoded imports. A container's reported duration must never
# determine an allocation. The Node runner limits WAV data to 512 MiB.
_MAX_NORMALIZED_SECONDS = 8 * 60 * 60
_MAX_RUNNER_WAV_BYTES = 512 * 1024 * 1024


@contextmanager
def _audio_stream(
    source: Path | io.BytesIO,
) -> Iterator[tuple[av.container.InputContainer, av.audio.stream.AudioStream]]:
    try:
        import av
    except ImportError as exc:
        raise TranscriptionError(
            "The bundled audio decoder is unavailable. Reinstall the app dependencies."
        ) from exc

    try:
        # Give FFmpeg an open local file, never a URL. Restrict its demuxers
        # and prevent a container from opening more inputs through a protocol.
        with (
            source.open("rb") if isinstance(source, Path) else source as handle,
            av.open(
                handle,
                options={"format_whitelist": _FORMATS, "protocol_whitelist": "none"},
            ) as container,
        ):
            streams = container.streams.audio
            if not streams:
                raise TranscriptionError("The selected file contains no audio stream.")
            yield container, streams[0]
    except (OSError, ValueError, av.FFmpegError) as exc:
        raise TranscriptionError(f"Could not decode the audio: {exc}") from exc


def _validate_rate(rate: int) -> None:
    if rate < _MIN_SOURCE_SAMPLE_RATE_HZ:
        raise TranscriptionError(
            f"Could not read the audio: the file declares a sample rate of {rate} Hz, "
            f"and the lowest the decoder accepts is {_MIN_SOURCE_SAMPLE_RATE_HZ} Hz."
        )


def _normalized_blocks(
    source: Path | io.BytesIO,
    target_rate: int,
    check_canceled: Callable[[], None] | None,
) -> Iterator[np.ndarray]:
    with _audio_stream(source) as (container, stream):
        import av

        _validate_rate(stream.codec_context.sample_rate)
        # Planar float in the file's own channel layout: asking the resampler
        # for "mono" mixes at 0.707 * (L + R), so two identical channels at 0.9
        # came out at 1.27 and clipped. The mono signal is the mean of the
        # channels below, which stays inside the source's own range. Every
        # container goes through here, so WAV, FLAC, MP3, M4A, Ogg and the
        # Node runner's converted WAV mix alike.
        resampler = av.AudioResampler(format="fltp", rate=target_rate)
        total = 0

        def resampled_frames() -> Iterator[av.AudioFrame]:
            for packet in container.demux():
                if check_canceled is not None:
                    check_canceled()
                if packet.stream.index != stream.index:
                    continue
                for frame in packet.decode():
                    _validate_rate(frame.sample_rate)
                    yield from resampler.resample(frame)
            yield from resampler.resample(None)

        for frame in resampled_frames():
            total += frame.samples
            if total > _MAX_NORMALIZED_SECONDS * target_rate:
                raise TranscriptionError("The decoded audio exceeds eight hours.")
            samples = frame.to_ndarray().mean(axis=0, dtype=np.float32)
            np.nan_to_num(samples, copy=False, nan=0.0, posinf=0.0, neginf=0.0)
            np.clip(samples, -1.0, 1.0, out=samples)
            yield samples
        if not total:
            raise TranscriptionError("The selected file contains no decodable audio.")


def decode_normalized_audio(
    source: Path | io.BytesIO,
    *,
    target_rate: int,
    check_canceled: Callable[[], None] | None = None,
) -> np.ndarray:
    """Read normalized mono samples without storing the original decoded channels."""
    try:
        # Keep one growing float32 buffer. Joining a list of decoded blocks
        # would briefly hold the entire waveform twice.
        output = io.BytesIO()
        with closing(_normalized_blocks(source, target_rate, check_canceled)) as blocks:
            for samples in blocks:
                output.write(memoryview(samples))
        return np.frombuffer(output.getbuffer(), dtype=np.float32)
    except (MemoryError, OverflowError) as exc:
        raise TranscriptionError(f"Could not hold the decoded audio: {exc}") from exc


def pcm16_wav_of(
    source: Path | io.BytesIO,
    *,
    target_rate: int,
    check_canceled: Callable[[], None] | None = None,
) -> bytes:
    """Any audio the decoder reads, as a mono 16-bit WAV at ``target_rate``:
    what a cloud engine that takes only such a WAV (Meta, Gemini) is sent for
    an import in another format, rate or channel count."""
    samples = decode_normalized_audio(
        source, target_rate=target_rate, check_canceled=check_canceled
    )
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    return pcm16_wav_bytes(pcm.tobytes(), target_rate)


def is_native_riff_wav(source: Path) -> bool:
    """Whether the existing Node WAV reader can decode the file's encoding."""
    with source.open("rb") as handle:
        header = handle.read(12)
    if header[:4] != b"RIFF" or header[8:12] != b"WAVE":
        return False
    with _audio_stream(source) as (_, stream):
        return stream.codec_context.name in _RIFF_PCM_CODECS


def write_normalized_wav(
    source: Path,
    destination: Path,
    *,
    check_canceled: Callable[[], None] | None = None,
) -> None:
    """Write the decoder's output straight to a runner-compatible PCM16 WAV."""
    blocks = _normalized_blocks(source, AUDIO_SAMPLE_RATE, check_canceled)
    with closing(blocks), wave.open(str(destination), "wb") as wav:
        wav.setparams((1, 2, AUDIO_SAMPLE_RATE, 0, "NONE", "not compressed"))
        written = 0
        for samples in blocks:
            written += samples.size * 2
            if written > _MAX_RUNNER_WAV_BYTES:
                raise TranscriptionError(
                    "The decoded audio is too large for the local ONNX runtime."
                )
            pcm = np.clip(samples * 32768, -32768, 32767).astype("<i2")
            wav.writeframesraw(pcm)


def audio_duration_seconds(path: Path) -> float | None:
    """Get the first audio stream's duration when the file reports it."""
    try:
        with wave.open(str(path), "rb") as wav:
            rate = wav.getframerate()
            if rate > 0:
                return wav.getnframes() / rate
    except (EOFError, OSError, wave.Error):
        pass
    try:
        with _audio_stream(path) as (container, stream):
            if stream.duration is not None and stream.time_base is not None:
                seconds = float(stream.duration * stream.time_base)
                if seconds > 0:
                    return seconds
            if (
                len(container.streams) == 1
                and container.duration is not None
                and container.duration > 0
            ):
                import av

                return container.duration / av.time_base
    except TranscriptionError:
        pass
    return None
