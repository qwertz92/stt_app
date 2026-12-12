"""Audio files offered by the import dialog reach each local runtime as speech samples."""

from __future__ import annotations

import io
import json
import queue
import shutil
import wave
from collections import deque
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest

from stt_app.config import AUDIO_SAMPLE_RATE, PARAKEET_MODEL_SIZE
from stt_app.transcriber._audio_decode import (
    audio_duration_seconds,
    decode_normalized_audio,
)
from stt_app.transcriber.base import TranscriptionCanceled, TranscriptionError
from stt_app.transcriber.local_granite_ctc import LocalGraniteCtcTranscriber
from stt_app.transcriber.local_nemotron import LocalNemotronTranscriber
from stt_app.transcriber.local_onnx_asr import LocalOnnxAsrTranscriber, read_local_audio
from stt_app.transcriber.local_webgpu_asr import (
    LocalOnnxWebGpuTranscriber,
    _NodeProcessState,
)


def _tone(sample_rate: int) -> np.ndarray:
    return (
        0.3 * np.sin(np.arange(sample_rate) * (2 * np.pi * 440 / sample_rate))
    ).astype(np.float32)


def _assert_import_tone(waveform: np.ndarray) -> None:
    # Lossy MP3 can reduce gain. Check that the samples reproduce the tone,
    # including its sign and frequency, rather than decode as noise or silence.
    reference = _tone(AUDIO_SAMPLE_RATE)
    assert waveform.shape == reference.shape
    assert waveform.max() == pytest.approx(reference.max(), rel=0.15)
    assert np.corrcoef(waveform, reference)[0, 1] > 0.99


def _write_wave(path: Path, sample_rate: int, sample_width: int) -> None:
    samples = (_tone(sample_rate) * (1 << (sample_width * 8 - 1))).astype("<i4")
    packed = samples.view(np.uint8).reshape(-1, 4)[:, :sample_width]
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(sample_width)
        handle.setframerate(sample_rate)
        handle.writeframes(packed.tobytes())


def _write_encoded_tone(path: Path, codec: str | None = None) -> None:
    if codec is None:
        # Use the same one-second tone in pre-encoded MP3 and Vorbis fixtures.
        # PyAV's Windows wheels decode both formats without the encoders.
        fixture = Path(__file__).with_name("data") / f"import_tone{path.suffix}"
        shutil.copyfile(fixture, path)
        return
    sample_rate = 48_000
    waveform = _tone(sample_rate)
    with av.open(str(path), "w") as container:
        stream = container.add_stream(codec, rate=sample_rate)
        stream.layout = "mono"
        for start in range(0, waveform.size, 1024):
            frame = av.AudioFrame.from_ndarray(
                waveform[None, start : start + 1024], format="flt", layout="mono"
            )
            frame.sample_rate = sample_rate
            frame.pts = start
            frame.time_base = Fraction(1, sample_rate)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)


@pytest.fixture(params=["mp3", "24-bit wav"])
def audio_file(request, tmp_path):
    if request.param == "24-bit wav":
        path = tmp_path / "tone.wav"
        _write_wave(path, AUDIO_SAMPLE_RATE, 3)
        return path

    path = tmp_path / "tone.mp3"
    _write_encoded_tone(path)
    return path


@pytest.mark.parametrize("runtime", ["granite", "nemotron", "onnx-asr"])
def test_local_runtime_decodes_real_import_before_inference(
    runtime, audio_file, monkeypatch
):
    decoded = []

    def recognize(waveform, *, sample_rate=AUDIO_SAMPLE_RATE):
        decoded.append(waveform)
        assert sample_rate == AUDIO_SAMPLE_RATE
        return "recognized tone"

    if runtime == "granite":
        transcriber = LocalGraniteCtcTranscriber()
        monkeypatch.setattr(transcriber, "_load_model", lambda: (object(), object()))
        monkeypatch.setattr(
            transcriber,
            "_transcribe_window",
            lambda waveform, *_unused: recognize(waveform),
        )
    elif runtime == "nemotron":
        transcriber = LocalNemotronTranscriber()
        monkeypatch.setattr(transcriber, "_transcribe_samples", recognize)
    else:
        transcriber = LocalOnnxAsrTranscriber(PARAKEET_MODEL_SIZE)
        monkeypatch.setattr(
            transcriber, "_load_model", lambda: SimpleNamespace(recognize=recognize)
        )

    assert transcriber.transcribe_batch(audio_file) == "recognized tone"
    (waveform,) = decoded
    assert waveform.dtype == np.float32
    _assert_import_tone(waveform)


@pytest.mark.parametrize("runtime", ["granite", "onnx-asr"])
def test_cancel_after_wav_decode_skips_cold_model_load(runtime, tmp_path, monkeypatch):
    path = tmp_path / "tone.wav"
    _write_wave(path, AUDIO_SAMPLE_RATE, 2)
    transcriber = (
        LocalGraniteCtcTranscriber()
        if runtime == "granite"
        else LocalOnnxAsrTranscriber(PARAKEET_MODEL_SIZE)
    )
    canceled = False
    readframes = wave.Wave_read.readframes

    def cancel_during_read(handle, count):
        nonlocal canceled
        result = readframes(handle, count)
        canceled = True
        return result

    def load_model():
        pytest.fail("A canceled import must not load a model.")

    monkeypatch.setattr(wave.Wave_read, "readframes", cancel_during_read)
    monkeypatch.setattr(transcriber, "_load_model", load_model)
    transcriber.set_cancel_check(lambda: canceled)

    with pytest.raises(TranscriptionCanceled):
        transcriber.transcribe_batch(path)


def test_node_receives_a_native_or_normalized_absolute_wav(audio_file, monkeypatch):
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026", device="cpu"
    )
    process = SimpleNamespace(stdin=io.StringIO(), poll=lambda: 0)
    transcriber._process_state = _NodeProcessState(process, queue.Queue(), deque())
    monkeypatch.setattr(transcriber, "_ensure_process", lambda: None)
    sent_paths = []

    def reply(_state, _deadline):
        request = json.loads(process.stdin.getvalue())
        sent = Path(request["audioPath"])
        sent_paths.append(sent)
        assert sent.is_absolute()
        assert sent.suffix == ".wav"
        with wave.open(str(sent), "rb") as wav:
            assert wav.getnchannels() == 1
            assert wav.getframerate() == AUDIO_SAMPLE_RATE
            assert wav.getnframes() == AUDIO_SAMPLE_RATE
            assert wav.getsampwidth() == (3 if audio_file.suffix == ".wav" else 2)
            if audio_file.suffix != ".wav":
                samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
                _assert_import_tone(samples / 32768.0)
        return {"id": request["id"], "ok": True, "text": "recognized tone"}

    monkeypatch.setattr(transcriber, "_read_json_message", reply)
    monkeypatch.chdir(audio_file.parent)
    assert transcriber.transcribe_batch(audio_file.name) == "recognized tone"
    (sent,) = sent_paths
    if audio_file.suffix == ".wav":
        assert sent == audio_file
    else:
        assert sent != audio_file
        assert not sent.exists()
    assert audio_file.is_file()


@pytest.mark.parametrize(
    ("suffix", "codec"),
    [
        ("m4a", "aac"),
        ("flac", "flac"),
        ("ogg", None),
        ("opus", "libopus"),
        ("webm", "libopus"),
        ("wav", "pcm_f32le"),
    ],
)
def test_normalized_audio_and_duration_of_other_advertised_formats(
    tmp_path, suffix, codec
):
    path = tmp_path / f"tone.{suffix}"
    _write_encoded_tone(path, codec)

    samples = decode_normalized_audio(path, target_rate=AUDIO_SAMPLE_RATE)
    assert samples.dtype == np.float32
    assert samples.size / AUDIO_SAMPLE_RATE == pytest.approx(1.0, abs=0.03)
    assert samples.max() > 0.2
    assert samples.min() < -0.2
    assert audio_duration_seconds(path) == pytest.approx(1.0, abs=0.05)


def test_normalization_failure_cleans_node_temporary_file(tmp_path, monkeypatch):
    from stt_app.transcriber import _audio_decode, local_webgpu_asr

    source = tmp_path / "tone.mp3"
    _write_encoded_tone(source)
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026", device="cpu"
    )
    destinations = []
    write_normalized_wav = local_webgpu_asr.write_normalized_wav

    def write_and_track(path, destination, **kwargs):
        destinations.append(destination)
        return write_normalized_wav(path, destination, **kwargs)

    def start_process():
        pytest.fail("The runner must not start after a failed decode.")

    monkeypatch.setattr(transcriber, "_ensure_process", start_process)
    monkeypatch.setattr(local_webgpu_asr, "write_normalized_wav", write_and_track)
    monkeypatch.setattr(_audio_decode, "_MAX_RUNNER_WAV_BYTES", 1024)

    with pytest.raises(TranscriptionError, match="too large"):
        transcriber.transcribe_batch(source)

    (temporary,) = destinations
    assert not temporary.exists()
    assert source.is_file()


def test_cancellation_between_packets_skips_remaining_decode(tmp_path):
    source = tmp_path / "tone.mp3"
    _write_encoded_tone(source)
    packets = 0

    def cancel():
        nonlocal packets
        packets += 1
        if packets == 3:
            raise TranscriptionCanceled()

    with pytest.raises(TranscriptionCanceled):
        decode_normalized_audio(
            source, target_rate=AUDIO_SAMPLE_RATE, check_canceled=cancel
        )
    source.unlink()  # Windows refuses this if the reader left its file open.


def _pcm_wav(sample_rate: int, hertz: float, *, channels: int = 1) -> bytes:
    """One second of a 16-bit PCM WAV holding a pure tone at `hertz`."""
    tone = 0.3 * np.sin(np.arange(sample_rate) * (2 * np.pi * hertz / sample_rate))
    pcm = np.repeat((tone * 32767).astype("<i2"), channels)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())
    return buffer.getvalue()


def _rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))


def _waveform_through(runtime: str, audio: bytes, monkeypatch) -> np.ndarray:
    """What the Granite CTC or Nemotron runtime hands its model for `audio`."""
    seen: list[np.ndarray] = []

    def recognize(waveform, *_unused):
        seen.append(waveform)
        return "recognized"

    if runtime == "granite":
        transcriber = LocalGraniteCtcTranscriber()
        monkeypatch.setattr(transcriber, "_load_model", lambda: (object(), object()))
        monkeypatch.setattr(transcriber, "_transcribe_window", recognize)
    else:
        transcriber = LocalNemotronTranscriber()
        monkeypatch.setattr(transcriber, "_transcribe_samples", recognize)
    assert transcriber.transcribe_batch(audio) == "recognized"
    (waveform,) = seen
    return waveform


@pytest.mark.parametrize("runtime", ["granite", "nemotron"])
def test_a_48_khz_wav_is_low_pass_filtered_on_its_way_to_16_khz(runtime, monkeypatch):
    """A 12 kHz tone is above the 8 kHz the 16 kHz target can hold. Linear
    interpolation has no filter: at 48 kHz it is a plain decimation, and the
    tone folds back as a full-strength 4 kHz tone (RMS 0.21). The resampler the
    MP3, M4A and FLAC imports already use filters it away. A 1 kHz tone inside
    the band must survive the same path."""
    out_of_band = _waveform_through(runtime, _pcm_wav(48_000, 12_000), monkeypatch)
    in_band = _waveform_through(runtime, _pcm_wav(48_000, 1_000), monkeypatch)

    assert out_of_band.size == pytest.approx(AUDIO_SAMPLE_RATE, abs=64)
    assert _rms(out_of_band[1_000:-1_000]) < 0.01
    assert in_band.size == pytest.approx(AUDIO_SAMPLE_RATE, abs=64)
    assert _rms(in_band[1_000:-1_000]) == pytest.approx(0.3 / 2**0.5, rel=0.05)


@pytest.mark.parametrize("runtime", ["granite", "nemotron"])
def test_a_16_khz_wav_never_goes_through_the_decoder(runtime, monkeypatch):
    """The app's own recordings and every 16 kHz import keep the fast reader."""
    from stt_app.transcriber import local_onnx_asr

    def refuse(*_args, **_kwargs):
        pytest.fail("A 16 kHz PCM WAV must not be decoded and resampled.")

    monkeypatch.setattr(local_onnx_asr, "decode_normalized_audio", refuse)

    waveform = _waveform_through(runtime, _pcm_wav(AUDIO_SAMPLE_RATE, 440), monkeypatch)

    assert waveform.size == AUDIO_SAMPLE_RATE


def test_onnx_asr_still_gets_the_files_own_rate_for_its_own_resampler(monkeypatch):
    """Parakeet resamples inside `onnx-asr` with a filter of its own, so its
    reader keeps handing over the file's rate untouched."""
    calls = []

    def recognize(waveform, *, sample_rate):
        calls.append((waveform.size, sample_rate))
        return "recognized"

    transcriber = LocalOnnxAsrTranscriber(PARAKEET_MODEL_SIZE)
    monkeypatch.setattr(
        transcriber, "_load_model", lambda: SimpleNamespace(recognize=recognize)
    )

    transcriber.transcribe_batch(_pcm_wav(48_000, 440))

    assert calls == [(48_000, 48_000)]


def _channel_wav(rate: int, *channels: float) -> bytes:
    """One second of 16-bit PCM, one 1 kHz sine per entry in `channels`, each at
    the amplitude given (0.0 is a silent channel)."""
    phase = np.sin(np.arange(rate) * (2 * np.pi * 1_000 / rate))
    columns = [(amplitude * phase * 32767).astype("<i2") for amplitude in channels]
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(len(channels))
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(np.stack(columns, axis=1).tobytes())
    return buffer.getvalue()


def _peak_and_clipped(samples: np.ndarray) -> tuple[float, int]:
    return float(np.abs(samples).max()), int((np.abs(samples) >= 0.999).sum())


@pytest.mark.parametrize(
    ("channels", "peak"),
    [
        ((0.9, 0.9), 0.9),  # identical channels: the mean is the channel itself
        ((0.8, 0.0), 0.4),  # one silent channel: half, as a mean does
        ((0.5,), 0.5),  # mono keeps its level
    ],
)
def test_the_mono_mix_of_a_44_1_khz_import_is_the_channel_mean(channels, peak):
    """PyAV's own stereo-to-mono mix is 0.707 * (L + R): identical channels at
    0.9 came out 27 % louder and 6,600 of 16,000 samples sat at full scale.
    The mono result is the mean of the channels, as the reader of 16 kHz WAV
    always did, and so never clips where the source did not."""
    audio = _channel_wav(44_100, *channels)

    waveform, rate = read_local_audio(audio, normalize_rate=True)

    assert rate == AUDIO_SAMPLE_RATE
    measured, clipped = _peak_and_clipped(waveform[1_000:-1_000])
    assert measured == pytest.approx(peak, abs=0.01)
    assert clipped == 0


def test_a_stereo_flac_is_mixed_to_mono_by_the_same_mean(tmp_path):
    """The mix is in the one decoder every container goes through."""
    path = tmp_path / "stereo.flac"
    rate = 44_100
    tone = (0.9 * np.sin(np.arange(rate) * (2 * np.pi * 1_000 / rate))).astype(
        np.float32
    )
    with av.open(str(path), "w") as container:
        stream = container.add_stream("flac", rate=rate)
        stream.layout = "stereo"
        for start in range(0, rate, 1024):
            block = tone[start : start + 1024]
            frame = av.AudioFrame.from_ndarray(
                np.stack([block, block]), format="fltp", layout="stereo"
            )
            frame.sample_rate = rate
            frame.pts = start
            frame.time_base = Fraction(1, rate)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)

    waveform = decode_normalized_audio(path, target_rate=AUDIO_SAMPLE_RATE)

    measured, clipped = _peak_and_clipped(waveform[1_000:-1_000])
    assert measured == pytest.approx(0.9, abs=0.01)
    assert clipped == 0
