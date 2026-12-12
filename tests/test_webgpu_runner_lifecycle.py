"""Exercise the real runner and parent protocol with an offline runtime stub."""

import io
import json
import os
import shutil
import subprocess
import wave
from pathlib import Path

import pytest

from stt_app.transcriber.base import TranscriptionError
from stt_app.transcriber.local_webgpu_asr import LocalOnnxWebGpuTranscriber


@pytest.fixture
def stub_runner(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed.")
    source = Path(__file__).resolve().parents[1] / "src/stt_app/webgpu_asr_runner.mjs"
    runner = tmp_path / source.name
    shutil.copyfile(source, runner)
    package = tmp_path / "node_modules/@huggingface/transformers"
    package.mkdir(parents=True)
    (package / "package.json").write_text(
        '{"type":"module","exports":"./stub.js"}', encoding="utf-8"
    )
    (package / "stub.js").write_text(
        """
        export const env = {};
        let active;
        let keepAlive;

        function load(device) {
          // Mimic ONNX WebGPU handles that outlive an inactive readline loop.
          keepAlive ??= setInterval(() => {}, 1000);
          if (active) throw new Error(`${active} was not released before ${device} loaded`);
          active = device;
          return {
            async dispose() {
              await new Promise((resolve) => setTimeout(resolve, 10));
              active = undefined;
            },
            async transcribe(audio) {
              if (device !== 'cpu' || audio[0] < 0) throw new Error(`${device} inference failed`);
              // Exceed the pipe buffer so incomplete output is observable.
              return 'x'.repeat(256 * 1024);
            },
          };
        }

        export async function pipeline(_task, _model, {device}) {
          const backend = load(device);
          const transcriber = async (audio) => ({text: await backend.transcribe(audio)});
          transcriber.dispose = backend.dispose;
          return transcriber;
        }

        export const AutoProcessor = {
          async from_pretrained() {
            const process = (_prompt, audio) => ({input_ids: {dims: [0]}, audio});
            process.apply_chat_template = () => '';
            process.batch_decode = (text) => [text];
            return process;
          },
        };

        export const GraniteSpeechForConditionalGeneration = {
          async from_pretrained(_model, {device}) {
            const backend = load(device);
            return {
              dispose: backend.dispose,
              async generate({audio}) {
                const text = await backend.transcribe(audio);
                return {slice: () => text};
              },
            };
          },
        };
        """,
        encoding="utf-8",
    )
    return node, runner


def _wav(sample, *, sample_rate=16_000, frames=160):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        wav_file.writeframes(sample.to_bytes(2, "little", signed=True) * frames)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("model", "shutdown"),
    [
        ("cohere-transcribe-2.0-nano", False),
        ("cohere-transcribe-2.0", False),
        ("granite-speech-5.0-2b", True),
    ],
)
def test_runner_keeps_runtime_after_bad_audio_and_flushes_before_exit(
    stub_runner, tmp_path, model, shutdown
):
    node, runner = stub_runner
    wav = tmp_path / "valid.wav"
    wav.write_bytes(_wav(1))
    commands = [
        {"id": 1, "command": "transcribe", "audioPath": str(tmp_path / "missing.wav")},
        {"id": 2, "command": "transcribe", "audioPath": str(wav)},
    ]
    if shutdown:
        commands.append({"command": "shutdown"})
    process = subprocess.run(
        [
            node,
            str(runner),
            "--server",
            "--model",
            model,
            "--model-path",
            str(tmp_path),
            "--device",
            "cpu",
        ],
        input="".join(json.dumps(command) + "\n" for command in commands),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    ready, invalid, success = map(json.loads, process.stdout.splitlines())
    assert ready["device"] == "cpu"
    assert invalid["id"] == 1 and invalid["ok"] is False
    assert "runtimeFailed" not in invalid
    assert success["id"] == 2 and success["ok"] is True
    assert success["device"] == "cpu"
    assert success["fallbackErrors"] == []
    assert success["text"] == "x" * (256 * 1024)


def test_parent_rejects_subtelephone_pcm_wav_and_keeps_warm_runner(
    stub_runner, tmp_path, monkeypatch
):
    node, runner = stub_runner
    transcriber = LocalOnnxWebGpuTranscriber(
        "cohere-transcribe-2.0-nano", device="cpu", node_path=node, runner_path=runner
    )
    monkeypatch.setattr(transcriber, "_ensure_snapshot", lambda: tmp_path)
    invalid = tmp_path / "below-minimum.wav"
    invalid.write_bytes(_wav(1, sample_rate=7_999))
    valid = tmp_path / "telephone.wav"
    valid.write_bytes(_wav(1, sample_rate=8_000))

    try:
        transcriber.preload_model()
        loaded = transcriber._process_state
        assert loaded is not None
        with pytest.raises(TranscriptionError, match="sample rate of 7999 Hz"):
            transcriber.transcribe_batch(invalid)
        assert transcriber.transcribe_batch(valid) == "x" * (256 * 1024)
        assert transcriber._process_state is loaded
    finally:
        transcriber.close()


@pytest.mark.parametrize(
    ("audio", "message"),
    [
        # 129 input frames fit, but 258 output frames exceed the limit.
        pytest.param(
            _wav(1, sample_rate=8_000, frames=129),
            "too many frames at 16000 Hz",
            id="resampled-frames",
        ),
        pytest.param(
            _wav(1) + b"\x00" * 220, "WAV file is too large", id="container-bytes"
        ),
    ],
)
def test_parent_rejects_oversized_wav_without_dropping_the_runner(
    stub_runner, tmp_path, monkeypatch, audio, message
):
    node, runner = stub_runner
    # Shrink only the copied runner's limits so each fixture stays under 1 KiB.
    source = runner.read_text(encoding="utf-8")
    for production, test_value in (
        ("MAX_WAV_DATA_BYTES = 512 * 1024 * 1024", "MAX_WAV_DATA_BYTES = 512"),
        (
            "MAX_WAV_CONTAINER_OVERHEAD_BYTES = 16 * 1024 * 1024",
            "MAX_WAV_CONTAINER_OVERHEAD_BYTES = 64",
        ),
        ("MAX_WAV_FRAMES = TARGET_SAMPLE_RATE * 60 * 60 * 8", "MAX_WAV_FRAMES = 256"),
    ):
        source = source.replace(production, test_value)
    runner.write_text(source, encoding="utf-8")
    transcriber = LocalOnnxWebGpuTranscriber(
        "cohere-transcribe-2.0-nano", device="cpu", node_path=node, runner_path=runner
    )
    monkeypatch.setattr(transcriber, "_ensure_snapshot", lambda: tmp_path)
    try:
        transcriber.preload_model()
        loaded = transcriber._process_state
        assert loaded is not None
        with pytest.raises(TranscriptionError, match=message):
            transcriber.transcribe_batch(audio)
        assert transcriber.transcribe_batch(_wav(1, sample_rate=8_000, frames=128)) == (
            "x" * (256 * 1024)
        )
        assert transcriber._process_state is loaded
    finally:
        transcriber.close()


def test_parent_retires_only_terminal_inference_failure_and_retries_webgpu(
    stub_runner, tmp_path, monkeypatch
):
    node, runner = stub_runner
    transcriber = LocalOnnxWebGpuTranscriber(
        "cohere-transcribe-2.0-nano", node_path=node, runner_path=runner
    )
    monkeypatch.setattr(transcriber, "_ensure_snapshot", lambda: tmp_path)
    try:
        transcriber.preload_model()
        loaded = transcriber._process_state
        assert loaded is not None
        with pytest.raises(TranscriptionError, match="can decode WAV input only"):
            transcriber.transcribe_batch(b"RIFF")
        assert transcriber._process_state is loaded

        with pytest.raises(TranscriptionError, match="cpu inference failed"):
            transcriber.transcribe_batch(_wav(-1))
        assert transcriber._process_state is None
        assert loaded.process.poll() is not None

        transcriber.preload_model()
        assert transcriber.runtime_device == "webgpu"
        assert transcriber.transcribe_batch(_wav(1)) == "x" * (256 * 1024)
        assert transcriber._process_state is None, "the first CPU fallback gets a retry"

        transcriber.preload_model()
        retry = transcriber._process_state
        assert retry is not None
        assert transcriber.runtime_device == "webgpu"
        assert transcriber.transcribe_batch(_wav(1)) == "x" * (256 * 1024)
        assert retry.process.poll() is not None
        warm_cpu = transcriber._process_state
        assert warm_cpu is not None and warm_cpu is not retry
        assert transcriber.transcribe_batch(_wav(1)) == "x" * (256 * 1024)
        assert transcriber.runtime_device == "cpu"
        assert transcriber._process_state is warm_cpu
        with pytest.raises(TranscriptionError) as failure:
            transcriber.transcribe_batch(_wav(-1))
        assert "webgpu inference failed" in str(failure.value)
        assert "cpu inference failed" in str(failure.value)
    finally:
        transcriber.close()


@pytest.mark.parametrize(
    "model", ["cohere-transcribe-2.0-nano", "cohere-transcribe-2.0"]
)
def test_a_partly_loaded_native_model_is_retired_before_cpu_fallback(
    stub_runner, tmp_path, monkeypatch, model
):
    node, runner = stub_runner
    stub = tmp_path / "node_modules/@huggingface/transformers/stub.js"
    # One native session has been created but the decoder fails. No
    # pipeline handle escapes, so the caller cannot invoke its dispose().
    source = stub.read_text(encoding="utf-8").replace(
        "active = device;",
        """active = device;
          if (device !== "cpu") throw new Error("decoder load failed");""",
    )
    stub.write_text(source, encoding="utf-8")
    transcriber = LocalOnnxWebGpuTranscriber(model, node_path=node, runner_path=runner)
    monkeypatch.setattr(transcriber, "_ensure_snapshot", lambda: tmp_path)
    original_spawn = transcriber._spawn_runner
    attempts = []

    def track(*args, **kwargs):
        assert all(process.poll() is not None for process in attempts)
        process = original_spawn(*args, **kwargs)
        attempts.append(process)
        return process

    monkeypatch.setattr(transcriber, "_spawn_runner", track)
    try:
        assert transcriber.transcribe_batch(_wav(1)) == "x" * (256 * 1024)
        assert len(attempts) >= 2
        assert transcriber.runtime_device == "cpu"
        assert "decoder load failed" in transcriber.runtime_details_text
    finally:
        transcriber.close()


@pytest.mark.parametrize("phase", ["load", "transcribe"])
@pytest.mark.parametrize("device", ["auto", "webgpu"])
def test_abnormal_exit_falls_back_only_within_the_device_policy(
    stub_runner, tmp_path, monkeypatch, phase, device
):
    node, runner = stub_runner
    runner.write_text(
        runner.read_text(encoding="utf-8").replace(
            "platform = process.platform,", 'platform = "linux",'
        ),
        encoding="utf-8",
    )
    stub = tmp_path / "node_modules/@huggingface/transformers/stub.js"
    injection = "active = device;" if phase == "load" else "async transcribe(audio) {"
    stub.write_text(
        stub.read_text(encoding="utf-8").replace(
            injection, injection + '\nif (device === "webgpu") process.exit(17);'
        ),
        encoding="utf-8",
    )
    transcriber = LocalOnnxWebGpuTranscriber(
        "cohere-transcribe-2.0-nano", device=device, node_path=node, runner_path=runner
    )
    monkeypatch.setattr(transcriber, "_ensure_snapshot", lambda: tmp_path)
    original_spawn = transcriber._spawn_runner
    attempts = []

    def track(*args, **kwargs):
        assert all(process.poll() == 17 for process in attempts)
        process = original_spawn(*args, **kwargs)
        attempts.append(process)
        return process

    monkeypatch.setattr(transcriber, "_spawn_runner", track)
    try:
        if device == "webgpu":
            with pytest.raises(TranscriptionError, match="runtime exited unexpectedly"):
                transcriber.transcribe_batch(_wav(1))
            assert len(attempts) == 1
        else:
            assert transcriber.transcribe_batch(_wav(1)) == "x" * (256 * 1024)
            assert transcriber.runtime_device == "cpu"
            assert "webgpu: " in transcriber.runtime_details_text
            assert "17" in transcriber.runtime_details_text
            assert len(attempts) == 2
    finally:
        transcriber.close()


@pytest.mark.parametrize("native_eof", [False] if os.name == "nt" else [True, False])
def test_stdout_eof_from_a_live_runner_is_not_a_device_crash(
    stub_runner, tmp_path, monkeypatch, native_eof
):
    node, runner = stub_runner
    stub = tmp_path / "node_modules/@huggingface/transformers/stub.js"
    # Node's Windows pipe can stay open after closeSync(1). Also run the
    # reader-notification case on POSIX, alongside the real descriptor close.
    close_output = "closeSync(1);" if native_eof else ""
    stub.write_text(
        'import { closeSync } from "node:fs";\n'
        + stub.read_text(encoding="utf-8").replace(
            "async transcribe(audio) {",
            "async transcribe(audio) {\n"
            'if (device === "webgpu") { '
            + close_output
            + " await new Promise(() => {}); }",
        ),
        encoding="utf-8",
    )
    transcriber = LocalOnnxWebGpuTranscriber(
        "cohere-transcribe-2.0-nano",
        node_path=node,
        runner_path=runner,
        request_timeout_s=8,
    )
    monkeypatch.setattr(transcriber, "_ensure_snapshot", lambda: tmp_path)
    try:
        transcriber.preload_model()
        state = transcriber._process_state
        assert state is not None and state.process.poll() is None
        if not native_eof:
            state.stdout_done.set()
        with pytest.raises(TranscriptionError, match="closed its output unexpectedly"):
            transcriber.transcribe_batch(_wav(1))
        assert transcriber._process_state is None
        assert state.process.poll() is not None
    finally:
        transcriber.close()


def test_a_partly_loaded_second_device_resumes_the_same_request_on_cpu(
    stub_runner, tmp_path, monkeypatch
):
    node, runner = stub_runner
    # Exercise the three-device policy even on a non-Windows development host.
    runner.write_text(
        runner.read_text(encoding="utf-8").replace(
            "platform = process.platform,", 'platform = "win32",'
        ),
        encoding="utf-8",
    )
    stub = tmp_path / "node_modules/@huggingface/transformers/stub.js"
    stub.write_text(
        stub.read_text(encoding="utf-8").replace(
            "active = device;",
            'active = device; if (device === "dml") throw new Error("decoder failed");',
        ),
        encoding="utf-8",
    )
    transcriber = LocalOnnxWebGpuTranscriber(
        "cohere-transcribe-2.0", node_path=node, runner_path=runner
    )
    monkeypatch.setattr(transcriber, "_ensure_snapshot", lambda: tmp_path)
    try:
        assert transcriber.transcribe_batch(_wav(1)) == "x" * (256 * 1024)
        assert transcriber.runtime_device == "cpu"
        assert "webgpu inference failed" in transcriber.runtime_details_text
        assert "decoder failed" in transcriber.runtime_details_text
    finally:
        transcriber.close()


@pytest.mark.parametrize(
    ("release_code", "diagnostic"),
    [
        ('throw new Error("device lost")', "device lost"),
        ("await new Promise(() => {})", "release timed out"),
    ],
)
def test_disposal_failure_does_not_block_another_device(
    stub_runner, tmp_path, monkeypatch, release_code, diagnostic
):
    node, runner = stub_runner
    stub = tmp_path / "node_modules/@huggingface/transformers/stub.js"
    stub.write_text(
        stub.read_text(encoding="utf-8").replace(
            "active = undefined;",
            f'if (device !== "cpu") {release_code}; active = undefined;',
        ),
        encoding="utf-8",
    )
    transcriber = LocalOnnxWebGpuTranscriber(
        "cohere-transcribe-2.0-nano",
        node_path=node,
        runner_path=runner,
        request_timeout_s=8,
    )
    monkeypatch.setattr(transcriber, "_ensure_snapshot", lambda: tmp_path)
    try:
        assert transcriber.transcribe_batch(_wav(1)) == "x" * (256 * 1024)
        assert transcriber.runtime_device == "cpu"
        assert diagnostic in transcriber.runtime_details_text
        with pytest.raises(TranscriptionError) as failure:
            transcriber.transcribe_batch(_wav(-1))
        assert diagnostic in str(failure.value)
        assert "cpu inference failed" in str(failure.value)
    finally:
        transcriber.close()


@pytest.mark.parametrize(
    "model", ["cohere-transcribe-2.0-nano", "cohere-transcribe-2.0"]
)
def test_failed_generation_retires_output_buffers_before_device_fallback(
    stub_runner, tmp_path, monkeypatch, model
):
    node, runner = stub_runner
    stub = tmp_path / "node_modules/@huggingface/transformers/stub.js"
    source = (
        stub.read_text(encoding="utf-8")
        .replace(
            "let active;",
            "let active; let liveOutputBuffers = 0;",
        )
        .replace(
            "active = device;",
            """
          if (liveOutputBuffers) throw new Error("GPU output survived session release");
          active = device;
        """,
        )
        .replace(
            "if (device !== 'cpu' || audio[0] < 0) throw new Error(`${device} inference failed`);",
            """
              if (device !== "cpu") {
                // A successful decoder step leaves a GPU output tensor in
                // generation's past-key-values cache. The next step throws,
                // bypassing the normal epilogue that disposes the cache.
                liveOutputBuffers += 1;
                throw new Error("decoder failed after creating its GPU cache");
              }
        """,
        )
    )
    stub.write_text(source, encoding="utf-8")
    # Keep the process count fixed on every host.
    runner.write_text(
        runner.read_text(encoding="utf-8").replace(
            "platform = process.platform,", 'platform = "linux",'
        ),
        encoding="utf-8",
    )
    transcriber = LocalOnnxWebGpuTranscriber(model, node_path=node, runner_path=runner)
    monkeypatch.setattr(transcriber, "_ensure_snapshot", lambda: tmp_path)
    original_spawn = transcriber._spawn_runner
    attempts = []

    def spawn(*args, **kwargs):
        assert all(process.poll() is not None for process in attempts)
        process = original_spawn(*args, **kwargs)
        attempts.append(process)
        return process

    monkeypatch.setattr(transcriber, "_spawn_runner", spawn)
    try:
        assert transcriber.transcribe_batch(_wav(1)) == "x" * (256 * 1024)
        assert len(attempts) == 2
        assert transcriber.runtime_device == "cpu"
        assert (
            "decoder failed after creating its GPU cache"
            in transcriber.runtime_details_text
        )
    finally:
        transcriber.close()
