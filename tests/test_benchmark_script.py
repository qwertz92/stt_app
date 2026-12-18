from __future__ import annotations

import csv
import importlib.util
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from stt_app import local_benchmark
from stt_app.benchmark_environment import CpuClockReading


def _load_benchmark_module():
    root = Path(__file__).resolve().parents[1]
    script_path = root / "scripts" / "benchmark_local.py"
    spec = importlib.util.spec_from_file_location("benchmark_local", script_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["benchmark_local"] = module
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


def test_benchmark_csv_writer_creates_run_and_summary_rows(tmp_path):
    module = _load_benchmark_module()
    run = module.BenchmarkRun(
        run_index=1,
        seconds=1.2,
        audio_duration_seconds=2.0,
        real_time_factor=0.6,
        transcript_chars=12,
        transcript_words=2,
        detected_language="en",
        language_probability=0.98,
    )
    case = module.BenchmarkCase(
        model="large-v3",
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.5,
        runs=[run],
    )
    out_path = tmp_path / "bench.csv"

    module._write_csv(out_path, [case])

    rows = list(csv.DictReader(out_path.read_text(encoding="utf-8").splitlines()))
    assert rows[0]["row_type"] == "run"
    assert rows[0]["model"] == "large-v3"
    assert rows[0]["device"] == "cpu"
    assert rows[0]["compute_type"] == "int8"
    assert rows[0]["run_index"] == "1"
    assert rows[1]["row_type"] == "summary"
    assert rows[1]["model"] == "large-v3"


def test_benchmark_csv_writer_neutralizes_spreadsheet_formulas(tmp_path):
    module = _load_benchmark_module()
    case = module.BenchmarkCase(
        model="@SUM(1,1)",
        device="auto",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.1,
        runs=[],
        runtime_details="-danger",
        error="=1+1",
    )
    out_path = tmp_path / "bench.csv"

    module._write_csv(out_path, [case])

    row = next(csv.DictReader(out_path.read_text(encoding="utf-8").splitlines()))
    assert row["model"] == "'@SUM(1,1)"
    assert row["runtime_details"] == "'-danger"
    assert row["error"] == "'=1+1"


def _csv_case(module):
    return module.BenchmarkCase(
        model="large-v3",
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.5,
        runs=[],
    )


def test_the_cli_csv_carries_the_hardware_facts(tmp_path):
    """`--csv-out` writes the same environment columns the history export does."""
    module = _load_benchmark_module()
    memory_modules = (
        "2 x 16 GB DDR5-6000, running at 6000 MT/s (48.0 GB/s per channel, theoretical)"
    )
    environment = local_benchmark.BenchmarkEnvironment(
        cpu="AMD Ryzen",
        logical_cpus=12,
        physical_cores=6,
        cpu_clock="4.70 GHz nominal",
        cpu_cache="L2 6 MB, L3 32 MB",
        memory="32.0 GB",
        memory_modules=memory_modules,
    )
    out_path = tmp_path / "bench.csv"

    module._write_csv(out_path, [_csv_case(module)], environment=environment)

    text = out_path.read_text(encoding="utf-8")
    header = next(iter(csv.reader(text.splitlines())))
    row = next(csv.DictReader(text.splitlines()))
    assert header[:9] == [
        "environment_os",
        "environment_python",
        "environment_cpu",
        "environment_logical_cpus",
        "environment_physical_cores",
        "environment_cpu_clock",
        "environment_cpu_cache",
        "environment_memory",
        "environment_memory_modules",
    ]
    assert row["environment_physical_cores"] == "6"
    assert row["environment_cpu_clock"] == "4.70 GHz nominal"
    assert row["environment_cpu_cache"] == "L2 6 MB, L3 32 MB"
    assert row["environment_memory_modules"] == memory_modules


def test_the_cli_csv_leaves_the_hardware_columns_empty_without_an_environment(
    tmp_path,
):
    module = _load_benchmark_module()
    out_path = tmp_path / "bench.csv"

    module._write_csv(out_path, [_csv_case(module)])

    row = next(csv.DictReader(out_path.read_text(encoding="utf-8").splitlines()))
    assert row["environment_physical_cores"] == ""
    assert row["environment_cpu_clock"] == ""
    assert row["environment_cpu_cache"] == ""
    assert row["environment_memory_modules"] == ""


def test_the_cli_csv_leaves_an_unknown_core_count_empty(tmp_path):
    """A collector that could not read the count must not write a bare 0."""
    module = _load_benchmark_module()
    out_path = tmp_path / "bench.csv"

    module._write_csv(
        out_path,
        [_csv_case(module)],
        environment=local_benchmark.BenchmarkEnvironment(cpu="AMD Ryzen"),
    )

    row = next(csv.DictReader(out_path.read_text(encoding="utf-8").splitlines()))
    assert row["environment_physical_cores"] == ""
    # `logical_cpus` is `os.cpu_count() or 0`: its 0 is the same unknown.
    assert row["environment_logical_cpus"] == ""


def test_successful_cases_filters_errors():
    module = _load_benchmark_module()
    ok_case = module.BenchmarkCase(
        model="large-v3",
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.5,
        runs=[
            module.BenchmarkRun(
                run_index=1,
                seconds=1.0,
                audio_duration_seconds=2.0,
                real_time_factor=0.5,
                transcript_chars=10,
                transcript_words=2,
                detected_language="en",
                language_probability=0.9,
            )
        ],
    )
    bad_case = module.BenchmarkCase(
        model="large-v3",
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.6,
        runs=[],
        error="failed",
    )

    successful = module._successful_cases([ok_case, bad_case])
    assert successful == [ok_case]


def test_normalize_webgpu_benchmark_devices_expands_groups():
    module = _load_benchmark_module()

    assert module.normalize_webgpu_benchmark_devices("gpu,cpu") == ["gpu", "cpu"]
    assert module.normalize_webgpu_benchmark_devices("all") == [
        "webgpu",
        "dml",
        "cpu",
    ]


def test_run_benchmark_cases_expands_webgpu_device_targets(monkeypatch, tmp_path):
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")

    def fake_webgpu_case(**kwargs):
        return local_benchmark.BenchmarkCase(
            model=kwargs["model_name"],
            device=kwargs["device"],
            compute_type="onnx-q4",
            download_seconds=0.0,
            load_seconds=0.1,
            runs=[],
        )

    monkeypatch.setattr(local_benchmark, "_run_webgpu_case", fake_webgpu_case)

    cases = local_benchmark.run_benchmark_cases(
        audio_path=audio_path,
        model_names=["cohere-transcribe-03-2026"],
        webgpu_devices="gpu,cpu",
    )

    assert [case.device for case in cases] == ["gpu", "cpu"]


def test_run_benchmark_cases_routes_nemotron_to_onnx_runtime(monkeypatch, tmp_path):
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")
    calls = []

    def fake_onnx_case(**kwargs):
        calls.append(kwargs)
        return local_benchmark.BenchmarkCase(
            model=kwargs["model_name"],
            device=kwargs["device"],
            compute_type="onnx-int4",
            download_seconds=0.0,
            load_seconds=0.1,
            runs=[],
        )

    monkeypatch.setattr(local_benchmark, "_run_onnx_case", fake_onnx_case)

    cases = local_benchmark.run_benchmark_cases(
        audio_path=audio_path,
        model_names=["nemotron-3.5-asr-streaming-0.6b-int4"],
        device="dml",
        webgpu_devices="all",
    )

    # Routed to the ORT GenAI case, and measured on the ONNX device targets:
    # "all" is webgpu/dml/cpu, and Nemotron has no WebGPU provider, so it runs
    # on DirectML and CPU rather than twice on DirectML.
    assert [call["device"] for call in calls] == ["dml", "cpu"]
    assert [case.compute_type for case in cases] == ["onnx-int4", "onnx-int4"]


def test_nemotron_is_measurable_on_a_pinned_device():
    """Settings lets Nemotron be pinned to a device, so it must be comparable.

    Before this the benchmark always ran it on `auto`, so the General tab
    offered a choice no measurement could support.
    """
    targets = local_benchmark.benchmark_device_targets

    assert targets("onnxruntime-genai", ["cpu"], "auto") == ["cpu"]
    assert targets("onnxruntime-genai", ["auto"], "auto") == ["auto"]
    # No WebGPU provider in ORT GenAI: every GPU flavour is DirectML, and the
    # duplicate is dropped instead of reporting one run twice.
    assert targets("onnxruntime-genai", ["webgpu", "dml", "cpu"], "auto") == [
        "dml",
        "cpu",
    ]
    assert targets("onnxruntime-genai", ["gpu", "cpu"], "auto") == ["dml", "cpu"]
    # Unchanged for the other runtimes.
    assert targets("onnx-webgpu", ["webgpu", "dml", "cpu"], "auto") == [
        "webgpu",
        "dml",
        "cpu",
    ]
    assert targets("faster-whisper", ["webgpu", "cpu"], "auto") == ["auto"]
    assert targets("onnx-asr", ["webgpu", "cpu"], "auto") == ["auto"]
    # The Granite CTC graph is CPU-only as well, so "All explicit targets"
    # must not measure the identical configuration once per requested device.
    assert targets("granite-ctc", ["webgpu", "dml", "cpu"], "auto") == ["auto"]


def test_run_benchmark_cases_does_not_route_unknown_model_to_faster_whisper(
    monkeypatch,
    tmp_path,
):
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")
    faster_calls = []
    monkeypatch.setattr(
        local_benchmark,
        "_run_case",
        lambda **kwargs: faster_calls.append(kwargs),
    )

    cases = local_benchmark.run_benchmark_cases(
        audio_path=audio_path,
        model_names=["future-local-model"],
    )

    assert faster_calls == []
    assert "Benchmark runtime" in str(cases[0].error)
    assert "Restart the app" in str(cases[0].error)


def test_nemotron_benchmark_defaults_to_auto_and_can_force_dml(monkeypatch, tmp_path):
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")
    instances = []

    class FakeNemotronTranscriber:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.runtime_device = "dml"
            self.runtime_details_text = "Fallback attempts: webgpu: unsupported"
            instances.append(self)

        def preload_model(self):
            pass

        def transcribe_batch(self, _audio_path):
            return "hello"

        def close(self):
            pass

    monkeypatch.setattr(
        "stt_app.transcriber.local_nemotron.LocalNemotronTranscriber",
        FakeNemotronTranscriber,
    )
    monkeypatch.setattr(local_benchmark, "_audio_duration_seconds", lambda _path: 1.0)

    case = local_benchmark._run_onnx_case(
        audio_path=audio_path,
        model_name="nemotron-3.5-asr-streaming-0.6b-int4",
        runs=1,
        language=None,
        warmup=False,
        device="dml",
        vad_filter=True,
    )

    assert instances[0].kwargs["language_mode"] == "auto"
    assert instances[0].kwargs["provider_order"] == ("dml",)
    assert instances[0].kwargs["use_runtime_vad"] is True
    assert case.runs[0].detected_language == ""
    assert case.runtime_details == "Fallback attempts: webgpu: unsupported"


def test_granite_ctc_is_benchmarked_on_the_cpu_with_its_own_language(
    monkeypatch, tmp_path
):
    """One case, on the CPU, whatever device the run asked for.

    The model has no language input and is CPU-only, so the benchmark must
    neither ask it for a language it cannot honour nor measure the identical
    configuration once per device target.
    """
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")
    instances = []

    class FakeGraniteCtcTranscriber:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.runtime_device = "cpu"
            self.runtime_details_text = ""
            instances.append(self)

        def preload_model(self):
            pass

        def transcribe_batch(self, _audio_path):
            return "hello world"

        def close(self):
            pass

    monkeypatch.setattr(
        "stt_app.transcriber.local_granite_ctc.LocalGraniteCtcTranscriber",
        FakeGraniteCtcTranscriber,
    )
    monkeypatch.setattr(local_benchmark, "_audio_duration_seconds", lambda _path: 1.0)

    planned = local_benchmark.planned_benchmark_cases(
        ["granite-5.0-470m-turboctc-multi"], "all", "auto", "int8"
    )
    assert [(case.device_target, case.display_compute_type) for case in planned] == [
        ("auto", "onnx-int8")
    ]

    cases = local_benchmark.run_benchmark_cases(
        audio_path=audio_path,
        model_names=["granite-5.0-470m-turboctc-multi"],
        runs=1,
        warmup=False,
        webgpu_devices="all",
    )

    assert len(instances) == 1
    assert instances[0].kwargs["language_mode"] == "auto"
    # CPU-only: the device policy is not a constructor argument at all.
    assert "device" not in instances[0].kwargs
    assert [case.error for case in cases] == [None]
    assert [case.device for case in cases] == ["cpu"]
    assert [case.compute_type for case in cases] == ["onnx-int8"]
    assert cases[0].runs[0].transcript == "hello world"


def test_benchmark_summary_includes_runtime_fallback_details():
    case = local_benchmark.BenchmarkCase(
        model="granite-speech-5.0-2b",
        device="cpu",
        compute_type="onnx-int8",
        download_seconds=0.0,
        load_seconds=1.0,
        runs=[],
        runtime_details="Fallback attempts: webgpu: operator unsupported",
    )

    summary = local_benchmark.format_benchmark_summary([case])

    assert "runtime: Fallback attempts: webgpu: operator unsupported" in summary


def test_benchmark_summary_lists_individual_runs_when_multiple():
    def _run(index, seconds, rtf):
        return local_benchmark.BenchmarkRun(
            run_index=index,
            seconds=seconds,
            audio_duration_seconds=10.0,
            real_time_factor=rtf,
            transcript_chars=0,
            transcript_words=0,
            detected_language="de",
            language_probability=float("nan"),
        )

    case = local_benchmark.BenchmarkCase(
        model="large-v3",
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=1.0,
        runs=[_run(1, 2.0, 0.2), _run(2, 3.0, 0.3)],
    )

    summary = local_benchmark.format_benchmark_summary([case])

    assert "run 1: 2.00s, rtf=0.200" in summary
    assert "run 2: 3.00s, rtf=0.300" in summary


def test_benchmark_summary_omits_run_list_for_single_run():
    case = local_benchmark.BenchmarkCase(
        model="large-v3",
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=1.0,
        runs=[
            local_benchmark.BenchmarkRun(
                run_index=1,
                seconds=2.0,
                audio_duration_seconds=10.0,
                real_time_factor=0.2,
                transcript_chars=0,
                transcript_words=0,
                detected_language="de",
                language_probability=float("nan"),
            )
        ],
    )

    summary = local_benchmark.format_benchmark_summary([case])

    assert "run 1:" not in summary


def test_run_benchmark_cases_can_cancel_between_cases(monkeypatch, tmp_path):
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")
    completed = []

    def fake_case(**kwargs):
        return local_benchmark.BenchmarkCase(
            model=kwargs["model_name"],
            device=kwargs["device"],
            compute_type=kwargs["compute_type"],
            download_seconds=0.0,
            load_seconds=0.1,
            runs=[],
        )

    monkeypatch.setattr(local_benchmark, "_run_case", fake_case)

    with pytest.raises(local_benchmark.BenchmarkCancelled):
        local_benchmark.run_benchmark_cases(
            audio_path=audio_path,
            model_names=["large-v3-turbo", "large-v3"],
            case_callback=completed.append,
            cancel_check=lambda: bool(completed),
        )

    assert [case.model for case in completed] == ["large-v3-turbo"]


def test_faster_whisper_case_reports_resolved_runtime_device(monkeypatch, tmp_path):
    from stt_app.transcriber import local_faster_whisper

    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")
    progress: list[str] = []

    class FakeWhisperModel:
        def __init__(self, model_path, **kwargs):
            assert model_path == str(tmp_path.absolute())
            assert kwargs["local_files_only"] is True
            self.model = SimpleNamespace(device="cpu")

        def transcribe(self, _audio_path, **_kwargs):
            segments = [SimpleNamespace(text="hello world")]
            info = SimpleNamespace(
                duration=2.0,
                language="en",
                language_probability=0.99,
            )
            return segments, info

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(WhisperModel=FakeWhisperModel),
    )
    monkeypatch.setattr(
        local_faster_whisper, "resolve_cached_whisper_snapshot", lambda *_a: tmp_path
    )
    monkeypatch.setattr(local_benchmark, "_audio_duration_seconds", lambda _path: 2.0)

    case = local_benchmark._run_case(
        audio_path=audio_path,
        model_name="large-v3-turbo",
        device="auto",
        compute_type="int8",
        runs=1,
        beam_size=5,
        language=None,
        vad_filter=False,
        warmup=False,
        threads=0,
        progress_callback=progress.append,
    )

    assert case.device == "cpu"
    assert case.runs[0].transcript == "hello world"
    assert any("loaded on cpu" in message for message in progress)


def test_webgpu_benchmark_case_closes_transcriber_when_preload_fails(
    monkeypatch,
    tmp_path,
):
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")
    instances = []

    class FakeWebGpuTranscriber:
        def __init__(self, **kwargs):
            self.closed = False
            instances.append(self)

        def preload_model(self):
            raise RuntimeError("load failed")

        def close(self):
            self.closed = True

    monkeypatch.setattr(
        "stt_app.transcriber.local_webgpu_asr.LocalOnnxWebGpuTranscriber",
        FakeWebGpuTranscriber,
    )

    with pytest.raises(RuntimeError, match="load failed"):
        local_benchmark._run_webgpu_case(
            audio_path=audio_path,
            model_name="cohere-transcribe-03-2026",
            runs=1,
            language="en",
            warmup=False,
        )

    assert instances
    assert instances[0].closed is True


# --- BenchmarkCase download_seconds tests ---


class TestBenchmarkDownloadSeconds:
    def test_benchmark_case_has_download_seconds(self):
        module = _load_benchmark_module()
        case = module.BenchmarkCase(
            model="large-v3-turbo",
            device="cpu",
            compute_type="int8",
            download_seconds=3.14,
            load_seconds=1.0,
            runs=[],
        )
        assert case.download_seconds == pytest.approx(3.14)

    def test_case_from_dict_parses_download_seconds(self):
        module = _load_benchmark_module()
        data = {
            "model": "large-v3",
            "device": "cpu",
            "compute_type": "int8",
            "download_seconds": 5.5,
            "load_seconds": 2.0,
            "runs": [],
        }
        case = module._case_from_dict(data)
        assert case.download_seconds == pytest.approx(5.5)

    def test_case_from_dict_defaults_download_to_zero(self):
        module = _load_benchmark_module()
        data = {
            "model": "large-v3",
            "device": "cpu",
            "compute_type": "int8",
            "load_seconds": 2.0,
            "runs": [],
        }
        case = module._case_from_dict(data)
        assert case.download_seconds == pytest.approx(0.0)

    def test_csv_includes_download_seconds_column(self, tmp_path):
        module = _load_benchmark_module()
        run = module.BenchmarkRun(
            run_index=1,
            seconds=1.0,
            audio_duration_seconds=2.0,
            real_time_factor=0.5,
            transcript_chars=10,
            transcript_words=2,
            detected_language="en",
            language_probability=0.9,
        )
        case = module.BenchmarkCase(
            model="large-v3-turbo",
            device="cpu",
            compute_type="int8",
            download_seconds=4.2,
            load_seconds=0.5,
            runs=[run],
        )
        out_path = tmp_path / "bench.csv"
        module._write_csv(out_path, [case])

        text = out_path.read_text(encoding="utf-8")
        assert "download_seconds" in text
        assert "4.2" in text


def test_every_local_model_is_dispatchable_by_the_benchmark(monkeypatch, tmp_path):
    """Drive the real dispatcher, not a second copy of the runtime table.

    `LOCAL_MODEL_RUNTIME` gained a new value when the onnx-asr engine landed and
    `run_benchmark_cases` did not learn it, so benchmarking either new model
    always failed with "Benchmark runtime ... is unknown". Asserting the table
    against a hardcoded set in the test could never catch that: it was the same
    table written twice.
    """
    from stt_app import local_benchmark
    from stt_app.config import VALID_MODEL_SIZES

    def fake_case(**kwargs) -> local_benchmark.BenchmarkCase:
        return local_benchmark.BenchmarkCase(
            model=kwargs.get("model_name", "?"),
            device=kwargs.get("device", "cpu"),
            compute_type="stub",
            download_seconds=0.0,
            load_seconds=0.0,
            runs=[],
            error=None,
            runtime_details="",
        )

    monkeypatch.setattr(local_benchmark, "_run_case", lambda **kw: fake_case(**kw))
    monkeypatch.setattr(local_benchmark, "_run_onnx_case", lambda **kw: fake_case(**kw))
    monkeypatch.setattr(
        local_benchmark, "_run_webgpu_case", lambda **kw: fake_case(**kw)
    )

    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"RIFF")

    for model_name in VALID_MODEL_SIZES:
        cases = local_benchmark.run_benchmark_cases(
            audio_path=audio,
            model_names=[model_name],
            runs=1,
            warmup=False,
            device="cpu",
            language=None,
        )
        assert cases, model_name
        for case in cases:
            assert "is unknown" not in str(case.error or ""), (
                f"{model_name}: {case.error}"
            )


@pytest.mark.parametrize(
    ("given", "received"),
    [
        (None, None),
        ("", None),
        ("  ", None),
        ("\t", None),
        (" de ", "de"),
        ("en", "en"),
    ],
)
def test_a_blank_language_is_no_language(tmp_path, monkeypatch, given, received):
    """`--language " "` is a truthy string, so `language or default` kept it:
    the English-only guard (removed with its model on 2026-12-08) refused the
    model for "the language '  '". The
    runner reads the language once, and blank is none."""
    seen: list[object] = []

    def fake_case(**kwargs) -> local_benchmark.BenchmarkCase:
        seen.append(kwargs.get("language"))
        return local_benchmark.BenchmarkCase(
            model=str(kwargs.get("model_name")),
            device="cpu",
            compute_type="stub",
            download_seconds=0.0,
            load_seconds=0.0,
            runs=[],
        )

    monkeypatch.setattr(local_benchmark, "_run_case", fake_case)
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"RIFF")

    local_benchmark.run_benchmark_cases(
        audio_path=audio,
        model_names=["large-v3"],
        runs=1,
        device="cpu",
        language=given,
    )

    assert seen == [received]


def test_a_case_runs_off_the_main_thread_so_ctrl_c_can_reach_the_model():
    """The in-process path must not block Ctrl+C inside the model call.

    `--no-isolated-case` used to call `_run_case` on the main thread, where a
    signal handler cannot run while the process sits in `InferenceSession.run`.
    """
    module = _load_benchmark_module()
    threads: list[str] = []

    def _fake_run_case(**_kwargs):
        threads.append(threading.current_thread().name)
        return local_benchmark.BenchmarkCase(
            model="parakeet-tdt-0.6b-v3",
            device="cpu",
            compute_type="int8",
            download_seconds=0.0,
            load_seconds=0.5,
            runs=[],
        )

    module._run_case = _fake_run_case
    case = module._run_case_threaded({"model_name": "parakeet-tdt-0.6b-v3"})

    assert case.model == "parakeet-tdt-0.6b-v3"
    assert threads == ["benchmark-case"], (
        "the case ran on the main thread, where Ctrl+C is not delivered until "
        "the blocking model call returns"
    )


def test_ctrl_c_during_a_case_sets_the_flag_the_model_polls():
    """The interrupt must reach the running model, not just the shell."""
    module = _load_benchmark_module()
    module._cancel_requested.clear()
    entered = threading.Event()
    observed: list[bool] = []

    def _fake_run_case(**_kwargs):
        entered.set()
        # Stand in for the blocking model call: poll the same check the real
        # transcribers are handed.
        for _ in range(200):
            if module._cancel_check():
                observed.append(True)
                raise local_benchmark.BenchmarkCancelled("Benchmark canceled.")
            time.sleep(0.01)
        raise AssertionError("the cancel flag never reached the case")

    module._run_case = _fake_run_case
    real_join = threading.Thread.join

    def _join_that_interrupts(self, timeout=None):
        real_join(self, timeout)
        # Scoped to the case thread by name: this patch is on the class, so
        # without the check any other thread joined while it is installed --
        # a pytest or Qt internal -- would take a KeyboardInterrupt meant for
        # the benchmark.
        if (
            self.name == "benchmark-case"
            and entered.is_set()
            and not module._cancel_requested.is_set()
        ):
            raise KeyboardInterrupt

    threading.Thread.join = _join_that_interrupts
    try:
        with pytest.raises(KeyboardInterrupt):
            module._run_case_threaded({"model_name": "parakeet-tdt-0.6b-v3"})
    finally:
        threading.Thread.join = real_join
        module._cancel_requested.clear()

    assert observed == [True], "the running case never saw the cancel"


def test_a_case_failure_is_reported_from_the_worker_thread():
    """An exception on the worker thread must not be swallowed."""
    module = _load_benchmark_module()

    def _fake_run_case(**_kwargs):
        raise RuntimeError("model load failed")

    module._run_case = _fake_run_case
    with pytest.raises(RuntimeError, match="model load failed"):
        module._run_case_threaded({"model_name": "large-v3"})


def test_the_case_hands_its_cancel_check_to_the_benchmark_run(tmp_path):
    """Without this the flag Ctrl+C sets never reaches the transcriber."""
    module = _load_benchmark_module()
    seen: dict[str, object] = {}

    def _fake_run(**kwargs):
        seen.update(kwargs)
        return [
            local_benchmark.BenchmarkCase(
                model="parakeet-tdt-0.6b-v3",
                device="cpu",
                compute_type="int8",
                download_seconds=0.0,
                load_seconds=0.5,
                runs=[],
            )
        ]

    module._shared_run_benchmark_cases = _fake_run
    module._run_case(
        audio_path=tmp_path / "sample.wav",
        model_name="parakeet-tdt-0.6b-v3",
        device="cpu",
        compute_type="int8",
        runs=1,
        beam_size=1,
        language=None,
        vad_filter=False,
        warmup=False,
        threads=0,
    )

    module._cancel_requested.clear()
    check = seen.get("cancel_check")
    assert callable(check), "the benchmark run was started without a cancel check"
    assert check() is False
    module._cancel_requested.set()
    try:
        assert check() is True, "the cancel check is not wired to the Ctrl+C flag"
    finally:
        module._cancel_requested.clear()


def test_a_failing_cancel_hook_still_closes_the_constructed_runtime(
    monkeypatch, tmp_path
):
    """The install used to sit outside the `try` that owns `close()`.

    The runtime is already constructed at that point -- for a local model that
    is a multi-gigabyte object and, for the Node runtime, a child process -- so
    a setter that raised leaked both for the life of the benchmark.
    """
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"")
    closed: list[bool] = []

    class FakeTranscriber:
        runtime_device = "cpu"
        runtime_details_text = ""

        def __init__(self, **_kwargs):
            pass

        def set_cancel_check(self, _cancel_check):
            raise RuntimeError("a subclass setter that raises")

        def preload_model(self):
            raise AssertionError("the load must not start after a failed install")

        def close(self):
            closed.append(True)

    monkeypatch.setattr(
        "stt_app.transcriber.local_onnx_asr.LocalOnnxAsrTranscriber",
        FakeTranscriber,
    )

    with pytest.raises(RuntimeError, match="setter that raises"):
        local_benchmark._run_onnx_case(
            audio_path=audio_path,
            model_name="parakeet-tdt-0.6b-v3",
            runs=1,
            language=None,
            warmup=False,
            device="cpu",
            vad_filter=False,
            cancel_check=lambda: False,
        )

    assert closed == [True], "the constructed runtime was leaked"


def test_a_long_faster_whisper_run_can_be_canceled_between_segments(
    monkeypatch, tmp_path
):
    """The run loop polls between runs, which is no help inside one recording.

    `segments` is a generator, so decoding happens as it is consumed -- the
    same place the app's own faster-whisper cancel checks.
    """
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"")
    consumed: list[int] = []
    stop_after = 2

    class FakeSegment:
        def __init__(self, index):
            self.text = f"segment {index}"

    class FakeInfo:
        duration = 10.0
        language = "de"
        language_probability = 0.99

    class FakeWhisperModel:
        model = None

        def __init__(self, *_args, **_kwargs):
            pass

        def transcribe(self, *_args, **_kwargs):
            def _segments():
                for index in range(100):
                    consumed.append(index)
                    yield FakeSegment(index)

            return _segments(), FakeInfo()

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        types.SimpleNamespace(WhisperModel=FakeWhisperModel),
    )
    from stt_app.transcriber import local_faster_whisper

    monkeypatch.setattr(
        local_faster_whisper, "resolve_cached_whisper_snapshot", lambda *_a: tmp_path
    )

    with pytest.raises(local_benchmark.BenchmarkCancelled):
        local_benchmark._run_case(
            audio_path=audio_path,
            model_name="large-v3",
            device="cpu",
            compute_type="int8",
            runs=1,
            beam_size=1,
            language="de",
            vad_filter=False,
            warmup=False,
            threads=0,
            cancel_check=lambda: len(consumed) > stop_after,
        )

    assert len(consumed) <= stop_after + 2, (
        f"the whole recording was decoded before the cancel: {len(consumed)} segments"
    )


def test_the_download_script_default_follows_the_app_default():
    """A hardcoded model here would silently fetch the wrong one offline.

    `scripts/download_model.py` is the documented way to pre-fetch for an
    air-gapped install, so its default has to be the model that install will
    actually try to use. Driven through `--help` rather than the parser
    object, because that is the text the offline instructions point at.
    """
    from stt_app.config import DEFAULT_MODEL_SIZE, MODEL_REPO_MAP

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / "download_model.py"), "--help"],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
        cwd=root,
        # argparse wraps its help at the terminal width, and a wide model id
        # would be split across two lines at 80 columns.
        env={**os.environ, "COLUMNS": "300"},
    )

    assert f"default: {DEFAULT_MODEL_SIZE}" in result.stdout, result.stdout
    assert DEFAULT_MODEL_SIZE in MODEL_REPO_MAP, (
        f"the default model {DEFAULT_MODEL_SIZE!r} is not one the script can download"
    )


def test_a_second_ctrl_c_is_not_swallowed_by_the_wind_down_wait():
    """One long `join(budget)` would discard every further interrupt.

    On Windows CPython's lock acquire ignores the interrupt flag, so a signal
    is only delivered once the call returns: measured, `join(6.0)` held a
    Ctrl+C sent at 0.5 s until 6.0 s. That is the same deferred-signal defect
    the case was moved off the main thread to avoid, and it was reintroduced
    in the cancel handler.
    """
    module = _load_benchmark_module()
    joins: list[float | None] = []
    real_join = threading.Thread.join

    def _recording_join(self, timeout=None):
        if self.name == "wind-down":
            joins.append(timeout)
        return real_join(self, timeout)

    stop = threading.Event()
    worker = threading.Thread(target=stop.wait, name="wind-down", daemon=True)
    worker.start()
    threading.Thread.join = _recording_join
    try:
        module._join_case_worker(worker, 0.5)
    finally:
        threading.Thread.join = real_join
        stop.set()
        real_join(worker, 5.0)

    assert len(joins) >= 2, f"the wait was not a poll loop: {joins}"
    assert all(timeout is not None and timeout <= 0.2 for timeout in joins), (
        f"a single long join swallows further interrupts: {joins}"
    )


def test_a_case_that_finished_as_the_interrupt_arrived_is_kept():
    """It is a measured result; discarding it contradicts what main() prints.

    The ordering is forced rather than raced: the patched join releases the
    case, waits for the worker to store its result, and only then raises.
    """
    module = _load_benchmark_module()
    module._cancel_requested.clear()
    finished = local_benchmark.BenchmarkCase(
        model="large-v3",
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.5,
        runs=[],
    )
    release = threading.Event()

    def _fake_run_case(**_kwargs):
        release.wait(5.0)
        return finished

    module._run_case = _fake_run_case
    real_join = threading.Thread.join
    interrupted = {"done": False}

    def _join_that_interrupts(self, timeout=None):
        if self.name == "benchmark-case" and not interrupted["done"]:
            interrupted["done"] = True
            release.set()
            real_join(self, 5.0)
            raise KeyboardInterrupt
        return real_join(self, timeout)

    threading.Thread.join = _join_that_interrupts
    try:
        case = module._run_case_threaded({"model_name": "large-v3"})
    finally:
        threading.Thread.join = real_join
        release.set()
        cancel_state = module._cancel_requested.is_set()
        module._cancel_requested.clear()

    assert interrupted["done"] is True
    assert case is finished, "a measured case was thrown away with the interrupt"
    # ...and the run still stops: the flag stays set, so the next case is
    # canceled at its first poll.
    assert cancel_state is True


def test_the_isolated_worker_reports_a_cancel_as_an_interrupt():
    """`BenchmarkCancelled` subclasses `RuntimeError`.

    The generic branch would record the user's own cancel as a failed
    benchmark case, which is written to the persistent history.
    """
    module = _load_benchmark_module()

    def _cancel(**_kwargs):
        raise local_benchmark.BenchmarkCancelled("Benchmark canceled.")

    module._run_case = _cancel

    class Queue:
        def __init__(self):
            self.items = []

        def put(self, item):
            self.items.append(item)

    queue = Queue()
    module._run_case_worker({"model_name": "large-v3"}, queue)

    assert queue.items == [{"ok": False, "error": "Interrupted by user."}]


def test_a_new_run_does_not_inherit_a_previous_cancel(monkeypatch):
    """`main()` in one interpreter twice: the flag must not survive."""
    module = _load_benchmark_module()
    module._cancel_requested.set()
    monkeypatch.setattr(sys, "argv", ["benchmark_local.py", "--list-models"])

    module.main()

    assert module._cancel_requested.is_set() is False


def test_the_cli_model_fallback_follows_the_faster_whisper_default():
    """`--models` unset must measure the app's own faster-whisper default."""
    from stt_app.config import DEFAULT_FASTER_WHISPER_MODEL_SIZE

    module = _load_benchmark_module()
    source = Path(module.__file__).read_text(encoding="utf-8")

    assert "fallback=[DEFAULT_FASTER_WHISPER_MODEL_SIZE]" in source
    assert '_parse_csv(args.models, fallback=["large-v3"])' not in source
    assert module._parse_csv(None, fallback=[DEFAULT_FASTER_WHISPER_MODEL_SIZE]) == [
        DEFAULT_FASTER_WHISPER_MODEL_SIZE
    ]


def test_an_interrupt_right_after_start_still_cancels_the_worker():
    """The window between `start()` and the poll loop is a few bytecodes wide.

    With `start()` outside the `try`, an interrupt landing there escapes
    without ever setting the cancel flag -- so the worker keeps loading a
    model that nothing will stop, and the flag stays clear for the rest of
    the process.
    """
    module = _load_benchmark_module()
    module._cancel_requested.clear()
    observed: list[bool] = []
    running = threading.Event()

    def _fake_run_case(**_kwargs):
        running.set()
        for _ in range(200):
            if module._cancel_check():
                observed.append(True)
                raise local_benchmark.BenchmarkCancelled("Benchmark canceled.")
            time.sleep(0.01)
        raise AssertionError("the cancel flag never reached the case")

    module._run_case = _fake_run_case
    real_start = threading.Thread.start

    def _start_then_interrupt(self):
        real_start(self)
        if self.name == "benchmark-case":
            running.wait(5.0)
            raise KeyboardInterrupt

    threading.Thread.start = _start_then_interrupt
    try:
        with pytest.raises(KeyboardInterrupt):
            module._run_case_threaded({"model_name": "large-v3"})
    finally:
        threading.Thread.start = real_start
        module._cancel_requested.clear()

    assert observed == [True], (
        "the interrupt escaped without setting the cancel flag, so the worker "
        "was left running"
    )


class _PipeBoundChild:
    """A child that cannot exit until its payload has been read.

    This is the coupling that makes the real deadlock, modelled exactly: a
    `multiprocessing.Queue.put` hands the pickled payload to a feeder thread
    that writes it into an OS pipe, and the child blocks at exit until the
    pipe is drained. Measured with the real classes on this machine, a
    payload of 8 KB still completed and 16 KB never did.
    """

    def __init__(self, payload: dict[str, object]) -> None:
        self._payload: dict[str, object] | None = payload
        self.terminated = False

    # -- the process half ------------------------------------------------
    def is_alive(self) -> bool:
        return self._payload is not None and not self.terminated

    def terminate(self) -> None:
        self.terminated = True

    def join(self, timeout=None) -> None:
        return None

    # -- the queue half --------------------------------------------------
    def get(self, timeout=None):
        if self._payload is None:
            raise queue.Empty
        payload, self._payload = self._payload, None
        return payload


def test_a_large_case_payload_is_read_before_the_child_is_waited_for(monkeypatch):
    """Reading the queue only after the child exits deadlocks forever.

    The payload carries every run's full transcript, so a few minutes of audio
    -- or a shorter clip with `--runs 3` -- outgrows the OS pipe buffer, the
    child blocks at exit until the parent drains it, and the parent will not
    drain it until the child exits. The wait had no budget, so the CLI hung
    with no output and no way out but Ctrl+C.
    """
    module = _load_benchmark_module()
    expected = {"ok": True, "case": {"transcript": "x" * 64_000}}
    child = _PipeBoundChild(expected)
    monkeypatch.setattr(module, "_worker_exited", lambda _process: not child.is_alive())

    result: dict[str, object] = {}

    def collect() -> None:
        result["payload"] = module._collect_worker_payload(child, child)

    reader = threading.Thread(target=collect, daemon=True)
    reader.start()
    reader.join(timeout=10.0)

    assert not reader.is_alive(), (
        "the payload was never read: the parent is waiting for a child that "
        "cannot exit until the parent reads"
    )
    assert result["payload"] == expected


def test_a_child_that_exits_without_a_payload_reports_no_result(monkeypatch):
    """A crashed worker must fall through to the exit-code error, not hang."""
    module = _load_benchmark_module()
    dead = SimpleNamespace(
        is_alive=lambda: False,
        terminate=lambda: None,
        join=lambda timeout=None: None,
    )
    empty_queue = SimpleNamespace(get=_raise_empty)
    monkeypatch.setattr(module, "_worker_exited", lambda _process: True)

    assert module._collect_worker_payload(dead, empty_queue) is None


def _raise_empty(timeout=None):
    raise queue.Empty


@pytest.mark.parametrize("job_admits", [True, False])
def test_windows_isolated_case_admits_work_only_in_its_job(monkeypatch, job_admits):
    module = _load_benchmark_module()
    # The fake child never dies, so the reap spins to its whole budget (2.0 s
    # in the script). 0.3 s still exceeds the 0.2 s per-join bound asserted
    # below, so a single `join(budget)` would still be caught.
    monkeypatch.setattr(module, "_TERMINATED_CHILD_JOIN_TIMEOUT_S", 0.3)
    calls: list[str] = []

    def _interrupting_collect(_process, _queue):
        calls.append("collect")
        raise KeyboardInterrupt

    child = SimpleNamespace(
        pid=99,
        sentinel=777,
        exitcode=1,
        start=lambda: calls.append("process start"),
        is_alive=lambda: True,
        terminate=lambda: calls.append("terminate"),
        join=lambda timeout=None: calls.append(f"join:{timeout}"),
    )
    admission = SimpleNamespace(
        poll=lambda _timeout: True,
        recv=lambda: True,
        send=lambda _value: calls.append("admit"),
        close=lambda: None,
    )
    context = SimpleNamespace(
        Queue=lambda: SimpleNamespace(close=lambda: None),
        Pipe=lambda: (admission, SimpleNamespace(close=lambda: None)),
        Process=lambda **_kwargs: child,
    )
    job = SimpleNamespace(
        adopt_handle=lambda handle: calls.append(f"job adopts {handle}") or job_admits,
        terminate=lambda: calls.append("end job"),
        close=lambda: calls.append("close job"),
    )
    monkeypatch.setattr(module, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(module.mp, "get_context", lambda _method: context)
    monkeypatch.setattr(module, "_WindowsJob", lambda: job)
    monkeypatch.setattr(module, "_collect_worker_payload", _interrupting_collect)
    monkeypatch.setattr(module, "_worker_exited", lambda _process: False)

    if job_admits:
        with pytest.raises(KeyboardInterrupt):
            module._run_case_isolated({})
        assert calls[:5] == [
            "process start",
            "job adopts 777",
            "admit",
            "collect",
            "end job",
        ]
    else:
        case = module._run_case_isolated({})
        assert "Windows refused to isolate" in case.error
        assert calls[:3] == ["process start", "job adopts 777", "terminate"]

    assert calls[-1] == "close job"
    joins = [call for call in calls if call.startswith("join:")]
    assert joins, f"the child was never reaped: {calls}"
    assert all(float(call.split(":")[1]) <= 0.2 for call in joins), (
        f"the wind-down was a single long join, which defers a second Ctrl+C: {calls}"
    )


def _synthetic_isolated_worker(params, output_queue, admission):
    module = _load_benchmark_module()

    def run_synthetic_case(**_kwargs):
        # A harmless stand-in for the isolated worker's Node process. It
        # never reads stdin, like a busy native call at the point of cancel.
        runtime = subprocess.Popen(
            [
                sys.executable,
                "-c",
                """
from pathlib import Path
import sys, time
directory = Path(sys.argv[1])
(directory / "ready").touch()
deadline = time.monotonic() + 8
while time.monotonic() < deadline:
    if (directory / "released").exists():
        (directory / "survived").touch()
        break
    time.sleep(0.02)
""",
                str(params["directory"]),
            ]
        )
        runtime.wait(timeout=12)

    module._run_case = run_synthetic_case
    module._run_case_worker(params, output_queue, admission)


def test_interrupting_an_isolated_case_stops_its_runtime(monkeypatch, tmp_path):
    module = _load_benchmark_module()

    def interrupt_when_ready(_process, _queue):
        deadline = time.monotonic() + 6
        while not (tmp_path / "ready").exists():
            assert time.monotonic() < deadline, "the runtime did not start"
            time.sleep(0.02)
        raise KeyboardInterrupt

    monkeypatch.setattr(module, "_run_case_worker", _synthetic_isolated_worker)
    monkeypatch.setattr(module, "_collect_worker_payload", interrupt_when_ready)
    with pytest.raises(KeyboardInterrupt):
        module._run_case_isolated({"directory": tmp_path})
    (tmp_path / "released").touch()
    time.sleep(0.5)
    assert not (tmp_path / "survived").exists()


def test_a_size_in_MB_means_the_same_thing_in_both_branches_of_the_column():
    """`--show-sizes` and the estimate print into the same column.

    One divided by 1024 and the other by 1000, both labelled MB, so the same
    model reported two different numbers -- Parakeet 670 against 639 -- and
    neither label named the unit it used.
    """
    module = _load_benchmark_module()

    assert module._bytes_to_human(670_000_000) == "670.00 MB"
    assert module._bytes_to_human(1_513_000_000) == "1.51 GB"
    assert module._bytes_to_human(999) == "999.00 B"
    assert module._bytes_to_human(1000) == "1.00 KB"
    assert module._bytes_to_human(None) == "-"
    assert module._bytes_to_human(-1) == "-"

    # The estimate branch prints `~{MODEL_ESTIMATED_SIZE_MB[model]} MB`, so the
    # two must agree for a model whose real size matches its estimate.
    from stt_app.config import MODEL_ESTIMATED_SIZE_MB

    estimated_mb = MODEL_ESTIMATED_SIZE_MB["parakeet-tdt-0.6b-v3"]
    assert module._bytes_to_human(estimated_mb * 1_000_000) == (
        f"{estimated_mb:.2f} MB"
    )


def _one_case(module, transcript: str):
    return module.BenchmarkCase(
        model="large-v3",
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=0.5,
        runs=[
            module.BenchmarkRun(
                run_index=1,
                seconds=1.2,
                audio_duration_seconds=2.0,
                real_time_factor=0.6,
                transcript_chars=len(transcript),
                transcript_words=len(transcript.split()),
                detected_language="de",
                language_probability=0.98,
                transcript=transcript,
            )
        ],
    )


def test_the_csv_export_survives_a_character_utf_8_cannot_encode(tmp_path):
    """A lone surrogate used to destroy the file the user picked.

    `--csv-out` is routinely an existing file, and the writer opened it
    directly: the truncate happened first and `UnicodeEncodeError` landed
    part-way through the rows. Measured before the fix, an 880-byte file of the
    user's came back as a 422-byte fragment.
    """
    module = _load_benchmark_module()
    out_path = tmp_path / "bench.csv"
    precious = b"the user's own spreadsheet\n" * 40
    out_path.write_bytes(precious)

    module._write_csv(out_path, [_one_case(module, "hallo \ud800 welt")])

    rows = list(csv.DictReader(out_path.read_text(encoding="utf-8").splitlines()))
    assert rows[0]["transcript"] == "hallo \ufffd welt"


def test_the_csv_export_drops_control_bytes_like_the_dialog_export_does(tmp_path):
    """The same run exported two ways must not differ in what it carries.

    UTF-8 encodes NUL and BEL happily, so these reached the CLI's file raw
    while the settings-dialog exporters replaced them with U+FFFD.
    """
    module = _load_benchmark_module()
    out_path = tmp_path / "bench.csv"

    module._write_csv(out_path, [_one_case(module, "a\x00b\x07c\x0bd")])

    body = out_path.read_bytes()
    assert b"\x00" not in body
    assert b"\x07" not in body
    assert b"\x0b" not in body
    rows = list(csv.DictReader(out_path.read_text(encoding="utf-8").splitlines()))
    assert rows[0]["transcript"] == "a\ufffdb\ufffdc\ufffdd"


def test_a_csv_export_that_fails_leaves_the_previous_file_untouched(tmp_path):
    """Build the bytes first; the destination is only ever replaced whole."""
    module = _load_benchmark_module()
    out_path = tmp_path / "bench.csv"
    precious = b"the user's own spreadsheet\n" * 40
    out_path.write_bytes(precious)

    class _Exploding:
        model = "large-v3"
        device = "cpu"
        compute_type = "int8"
        download_seconds = 0.0
        load_seconds = 0.5
        runtime_details = ""
        error = None
        requested_device = "auto"
        requested_compute_type = "int8"
        cpu_clock = CpuClockReading()

        @property
        def runs(self):
            raise RuntimeError("row building failed")

    with pytest.raises(RuntimeError, match="row building failed"):
        module._write_csv(out_path, [_Exploding()])

    assert out_path.read_bytes() == precious


def test_only_the_atomic_writer_touches_the_csv_target(tmp_path, monkeypatch):
    """Building the bytes first is half of it; the write must not truncate.

    `path.open("w")` empties the file before the first byte goes in, so a disk
    that fills up or a permission that changes mid-write still destroys what
    was there. The settings-dialog exporters already carry this property; this
    is the same one for the CLI writer.
    """
    module = _load_benchmark_module()
    target = tmp_path / "important.csv"
    target.write_bytes(b"THE USER'S EXISTING FILE")
    before = target.read_bytes()

    written: list[tuple[Path, int]] = []
    monkeypatch.setattr(
        local_benchmark,
        "atomic_write_bytes",
        lambda path, data: written.append((path, len(data))),
    )

    module._write_csv(target, [_one_case(module, "hallo welt")])

    assert [path for path, _size in written] == [target], (
        "the export did not go through the atomic writer"
    )
    assert written[0][1] > 0, "it handed the writer nothing"
    assert target.read_bytes() == before, (
        "something wrote to the target directly, around the atomic writer"
    )


def _planned_by_running(monkeypatch, tmp_path, **kwargs):
    """The (model, device, compute) sequence `run_benchmark_cases` itself runs.

    Every runtime is stubbed, so nothing is loaded and the only thing measured
    is which cases the runner iterates and what it announces for each of them.
    """
    audio_path = tmp_path / "sample.wav"
    audio_path.write_bytes(b"RIFF")
    seen: list[tuple[str, str]] = []

    def _fake_case(**call):
        seen.append((call["model_name"], call["device"]))
        return local_benchmark.BenchmarkCase(
            model=call["model_name"],
            device=call["device"],
            compute_type=call.get("compute_type", "onnx-int8"),
            download_seconds=0.0,
            load_seconds=0.1,
            runs=[],
        )

    monkeypatch.setattr(local_benchmark, "_run_case", _fake_case)
    monkeypatch.setattr(local_benchmark, "_run_webgpu_case", _fake_case)
    monkeypatch.setattr(local_benchmark, "_run_onnx_case", _fake_case)
    progress: list[str] = []
    cases = local_benchmark.run_benchmark_cases(
        audio_path=audio_path,
        progress_callback=progress.append,
        **kwargs,
    )
    return seen, [line for line in progress if line.startswith("[Case ")], cases


@pytest.mark.parametrize(
    ("model_names", "webgpu_devices", "device"),
    [
        (["large-v3", "large-v3-turbo"], "auto", "auto"),
        (["large-v3"], "all", "cpu"),
        (["cohere-transcribe-03-2026"], "all", "auto"),
        (["cohere-transcribe-03-2026", "large-v3"], "gpu,cpu", "auto"),
        (["nemotron-3.5-asr-streaming-0.6b-int4"], "all", "auto"),
        (["nemotron-3.5-asr-streaming-0.6b-int4"], "gpu,cpu", "auto"),
        (["parakeet-tdt-0.6b-v3"], "all", "auto"),
    ],
)
def test_the_planned_cases_are_the_ones_the_runner_measures(
    monkeypatch, tmp_path, model_names, webgpu_devices, device
):
    planned = local_benchmark.planned_benchmark_cases(
        model_names, webgpu_devices, device, "int8"
    )
    seen, progress, cases = _planned_by_running(
        monkeypatch,
        tmp_path,
        model_names=model_names,
        webgpu_devices=webgpu_devices,
        device=device,
        compute_type="int8",
    )

    assert [(item.model, item.device_target) for item in planned] == seen
    assert [(case.model, case.device) for case in cases] == seen
    total = len(planned)
    assert progress == [
        f"[Case {index}/{total}] {item.model} "
        f"({item.device_target}/{item.display_compute_type})"
        for index, item in enumerate(planned, start=1)
    ]


def test_planning_rejects_an_unsupported_device_target_before_anything_runs():
    with pytest.raises(ValueError, match="Unsupported ONNX device target"):
        local_benchmark.planned_benchmark_cases(["large-v3"], "quantum", "auto", "int8")


def _case_with_rtf(model: str, rtf: float) -> local_benchmark.BenchmarkCase:
    return local_benchmark.BenchmarkCase(
        model=model,
        device="cpu",
        compute_type="int8",
        download_seconds=0.0,
        load_seconds=1.0,
        runs=[
            local_benchmark.BenchmarkRun(
                run_index=1,
                seconds=rtf * 2,
                audio_duration_seconds=2.0,
                real_time_factor=rtf,
                transcript_chars=0,
                transcript_words=0,
                detected_language="",
                language_probability=math.nan,
                transcript="",
            )
        ],
    )


def test_the_summary_names_the_best_among_measured_cases_only():
    """`min` over a NaN depends on the order the cases come in -- NaN compares
    False both ways, so the first case wins whatever its number -- and a
    stored run whose numbers were null has NaN there."""
    unmeasured = _case_with_rtf("alpha", math.nan)
    measured = _case_with_rtf("beta", 0.5)

    summary = local_benchmark.format_benchmark_summary([unmeasured, measured])

    assert "Fastest average latency: beta on cpu (1.00s)" in summary
    assert "Best real-time factor: beta on cpu (0.500)" in summary

    alone = local_benchmark.format_benchmark_summary([unmeasured])

    assert "Fastest average latency" not in alone
    assert "Best real-time factor" not in alone


@pytest.mark.parametrize("answer", ["", "n", "ye", "skip"])
def test_a_download_requires_confirmation(monkeypatch, answer):
    module = _load_benchmark_module()
    downloaded = []
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)
    monkeypatch.setattr(
        module, "find_cached_models", lambda _directory: ["large-v3-turbo"]
    )
    monkeypatch.setattr(module, "download_model_snapshot", downloaded.append)

    assert module._ensure_models_available(["large-v3-turbo", "large-v3"]) == {
        "large-v3-turbo": 0.0
    }
    assert downloaded == []


@pytest.mark.parametrize("answer", ["y", " YES "])
def test_a_confirmed_download_holds_the_shared_cache_slot(monkeypatch, answer):
    from stt_app.model_download_coordinator import model_download_coordinator

    module = _load_benchmark_module()
    coordinator = model_download_coordinator()
    seen = []
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)
    monkeypatch.setattr(module, "find_cached_models", lambda _directory: [])
    monkeypatch.setattr(
        module,
        "download_model_snapshot",
        lambda name: seen.append((name, coordinator.active())),
    )

    download_times = module._ensure_models_available(["large-v3"])

    assert len(seen) == 1
    name, active = seen[0]
    assert name == "large-v3"
    assert active is not None
    assert (active.model_name, active.model_dir, active.explicit) == (name, "", True)
    assert download_times[name] > 0
    assert coordinator.active() is None


@pytest.mark.parametrize("has_waiter", [False, True])
def test_a_canceled_download_cleans_up_only_when_it_holds_the_slot(
    monkeypatch, has_waiter
):
    from stt_app.model_download_coordinator import model_download_coordinator
    from stt_app.transcriber import local_faster_whisper

    module = _load_benchmark_module()
    coordinator = model_download_coordinator()
    cleaned = []

    def interrupted(_name):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", lambda _prompt: "yes")
    monkeypatch.setattr(module, "find_cached_models", lambda _directory: [])
    monkeypatch.setattr(module, "download_model_snapshot", interrupted)
    monkeypatch.setattr(coordinator, "has_waiting_download", lambda *_args: has_waiter)

    def cleanup(name, directory, *, discard_staging):
        # Ctrl+C is the user's own cancel: finished staged files go too.
        assert discard_staging is True
        cleaned.append((name, directory, coordinator.active()))
        return SimpleNamespace(left_files=0)

    monkeypatch.setattr(
        local_faster_whisper,
        "cleanup_incomplete_model_download",
        cleanup,
    )

    with pytest.raises(KeyboardInterrupt):
        module._ensure_models_available(["large-v3"])

    assert coordinator.active() is None
    if has_waiter:
        assert cleaned == []
        return
    assert len(cleaned) == 1
    name, directory, active = cleaned[0]
    assert (name, directory) == ("large-v3", "")
    assert active is not None
    assert active.model_name == name


@pytest.mark.parametrize("failure", [False, True])
def test_the_cli_keeps_tokenizer_lookup_offline_during_measurement(
    monkeypatch, tmp_path, failure
):
    import huggingface_hub
    from huggingface_hub import constants
    from tokenizers import Tokenizer

    module = _load_benchmark_module()
    model = "large-v3"
    calls = []

    class OfflineTokenizerLookup(Exception):
        pass

    def fake_hub_download(*_args, **_kwargs):
        calls.append(constants.is_offline_mode())
        raise OfflineTokenizerLookup

    def measure(**kwargs):
        assert kwargs["offline_mode"] is True
        # faster-whisper tries this lookup when a cached tokenizer disappears
        # after its snapshot was checked. Do not open a connection in this test.
        with pytest.raises(OfflineTokenizerLookup):
            Tokenizer.from_pretrained("synthetic/tokenizer")
        if failure:
            raise RuntimeError("Measurement failed")
        return [
            module.BenchmarkCase(
                model=model,
                device="cpu",
                compute_type="int8",
                download_seconds=0.0,
                load_seconds=0.0,
                runs=[],
            )
        ]

    monkeypatch.setattr(constants, "HF_HUB_OFFLINE", False)
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", fake_hub_download)
    monkeypatch.setattr(module, "_shared_run_benchmark_cases", measure)
    params = {
        "audio_path": tmp_path / "sample.wav",
        "model_name": model,
        "device": "cpu",
        "compute_type": "int8",
        "runs": 1,
        "beam_size": 5,
        "language": None,
        "vad_filter": False,
        "warmup": False,
        "threads": 0,
    }

    if failure:
        with pytest.raises(RuntimeError, match="Measurement failed"):
            module._run_case(**params)
    else:
        assert module._run_case(**params).model == model

    assert calls == [True]
    assert not constants.is_offline_mode()


@pytest.mark.parametrize(
    ("target", "expected_order"),
    [
        ("cpu", ("cpu",)),
        ("dml", ("dml",)),
        ("gpu", ("dml",)),
        ("cuda", ("dml", "cpu")),
        ("auto", ("dml", "cpu")),
    ],
)
def test_the_cli_selects_the_nemotron_provider_and_reports_the_runtime(
    monkeypatch, tmp_path, target, expected_order
):
    module = _load_benchmark_module()
    model = "nemotron-3.5-asr-streaming-0.6b-int4"
    report = tmp_path / "report.json"
    audio = tmp_path / "sample.wav"
    audio.write_bytes(b"RIFF")
    instances = []

    class FakeNemotron:
        def __init__(self, *, provider_order, **kwargs):
            instances.append((provider_order, kwargs.get("offline_mode")))
            self.runtime_device = provider_order[-1]

        def preload_model(self):
            pass

        def transcribe_batch(self, _path):
            return "Hallo"

        def close(self):
            pass

    def reject_constant(value):
        pytest.fail(f"Invalid JSON number {value}")

    monkeypatch.setattr(
        "stt_app.transcriber.local_nemotron.LocalNemotronTranscriber", FakeNemotron
    )
    monkeypatch.setattr(module, "find_cached_models", lambda _directory: [model])
    monkeypatch.setattr(
        module, "collect_benchmark_environment", local_benchmark.BenchmarkEnvironment
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_local.py",
            str(audio),
            "--models",
            model,
            "--device",
            target,
            "--webgpu-devices",
            "webgpu",
            "--language",
            "de",
            "--no-isolated-case",
            "--json-out",
            str(report),
        ],
    )

    assert module.main() == 0

    assert instances == [(expected_order, True)]
    payload = json.loads(
        report.read_text(encoding="utf-8"), parse_constant=reject_constant
    )
    assert payload["device"] == target
    assert payload["language"] == "de"
    assert payload["isolated_case"] is False
    assert len(payload["results"]) == 1
    case = payload["results"][0]
    assert case["device"] == expected_order[-1]
    run = case["runs"][0]
    assert run["language_probability"] is None
    assert run["audio_duration_seconds"] is None
    assert run["real_time_factor"] is None
    assert run["seconds"] >= 0


def test_explicit_auto_does_not_send_a_language_code_to_faster_whisper(
    monkeypatch, tmp_path
):
    options = []

    def fake_whisper_case(**kwargs):
        options.append(kwargs["language"])
        return _one_case(local_benchmark, "Hallo")

    monkeypatch.setattr(local_benchmark, "_run_case", fake_whisper_case)

    cases = local_benchmark.run_benchmark_cases(
        audio_path=tmp_path / "sample.wav",
        model_names=["large-v3"],
        language=" Auto ",
    )

    assert options == [None]
    assert cases[0].error is None


@pytest.mark.parametrize("language", [None, "auto", "en"])
def test_granite_webgpu_receives_the_requested_language(
    monkeypatch, tmp_path, language
):
    modes = []

    class FakeGranite:
        runtime_device = "webgpu"

        def __init__(self, *, language_mode, **_kwargs):
            modes.append(language_mode)

        def preload_model(self):
            pass

        def transcribe_batch(self, _path):
            return "Hello"

        def close(self):
            pass

    monkeypatch.setattr(
        "stt_app.transcriber.local_webgpu_asr.LocalOnnxWebGpuTranscriber",
        FakeGranite,
    )

    cases = local_benchmark.run_benchmark_cases(
        audio_path=tmp_path / "sample.wav",
        model_names=["granite-speech-5.0-2b"],
        language=language,
    )

    assert modes == [language or "auto"]
    assert cases[0].runs[0].detected_language == ""


@pytest.mark.parametrize(
    ("warmup", "restart_on_cpu_fallback", "expected_device"),
    [(False, False, "mixed"), (True, False, "cpu"), (True, True, "mixed")],
)
def test_a_device_change_during_a_measured_run_cannot_rank_either_device(
    monkeypatch, tmp_path, warmup, restart_on_cpu_fallback, expected_device
):
    model = "granite-speech-5.0-2b"

    class FakeFallbackTranscriber:
        def __init__(self, *, device, **_kwargs):
            self.initial_device = device if device != "auto" else "webgpu"
            self.allow_fallback = device == "auto"
            self.is_model_loaded = False

        def preload_model(self):
            self.runtime_device = self.initial_device
            self.is_model_loaded = True

        def transcribe_batch(self, _path):
            if self.allow_fallback:
                self.runtime_device = "cpu"
                if restart_on_cpu_fallback:
                    self.is_model_loaded = False
            return "Hello"

        def close(self):
            pass

    monkeypatch.setattr(
        "stt_app.transcriber.local_webgpu_asr.LocalOnnxWebGpuTranscriber",
        FakeFallbackTranscriber,
    )
    monkeypatch.setattr(local_benchmark, "_audio_duration_seconds", lambda _path: 10.0)

    fallback, pinned = local_benchmark.run_benchmark_cases(
        audio_path=tmp_path / "sample.wav",
        model_names=[model],
        webgpu_devices="auto,webgpu",
        runs=2,
        warmup=warmup,
    )

    assert pinned.device == "webgpu"
    assert fallback.device == expected_device
    if expected_device == "cpu":
        assert model in local_benchmark.measured_fastest_devices([fallback, pinned])
    else:
        assert "WebGPU" in fallback.runtime_details
        assert "CPU" in fallback.runtime_details
        assert local_benchmark.measured_fastest_devices([fallback, pinned]) == {}
        assert local_benchmark.uncomparable_device_models([fallback, pinned]) == {
            model: ("webgpu",)
        }
