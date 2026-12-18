"""Tests for the pure parts of `local_benchmark` that need no measurement."""

from __future__ import annotations

import math

import pytest

from stt_app.config import MEASURED_DEVICE_MIN_GAIN
from stt_app.local_benchmark import (
    BenchmarkCase,
    BenchmarkRun,
    measured_fastest_devices,
    uncomparable_device_models,
)

_COHERE = "cohere-transcribe-03-2026"
_GRANITE = "granite-speech-5.0-2b"
_NEMOTRON = "nemotron-3.5-asr-streaming-0.6b-int4"


def _case(
    model: str,
    device: str,
    *rtfs: float,
    error: str | None = None,
) -> BenchmarkCase:
    """One measured case whose `avg_rtf` is the mean of ``rtfs``."""
    return BenchmarkCase(
        model=model,
        device=device,
        compute_type="onnx-q4",
        download_seconds=0.0,
        load_seconds=1.0,
        runs=[
            BenchmarkRun(
                run_index=index + 1,
                seconds=rtf * 10.0,
                audio_duration_seconds=10.0,
                real_time_factor=rtf,
                transcript_chars=4,
                transcript_words=1,
                detected_language="de",
                language_probability=math.nan,
            )
            for index, rtf in enumerate(rtfs)
        ],
        error=error,
    )


def test_the_clearly_faster_device_wins():
    cases = [_case(_COHERE, "webgpu", 0.30), _case(_COHERE, "cpu", 0.10)]

    assert measured_fastest_devices(cases) == {_COHERE: "cpu"}


def test_a_difference_inside_the_noise_keeps_the_default_first_device():
    """The runs of one case differ by a median of 4% on the development
    machine, so a 5% gap says nothing about which device is quicker -- and
    acting on it would cost a multi-gigabyte model reload for a result the next
    run reverses."""
    cases = [_case(_COHERE, "webgpu", 0.100), _case(_COHERE, "cpu", 0.095)]

    assert measured_fastest_devices(cases) == {_COHERE: "webgpu"}


@pytest.mark.parametrize(
    ("factor", "expected"),
    [
        # Exactly the required gain counts, one step short of it does not.
        (1.0 - MEASURED_DEVICE_MIN_GAIN, "cpu"),
        (1.0 - MEASURED_DEVICE_MIN_GAIN - 0.01, "cpu"),
        (1.0 - MEASURED_DEVICE_MIN_GAIN + 0.01, "webgpu"),
    ],
)
def test_the_gain_threshold_is_checked_on_both_sides(factor, expected):
    incumbent = 0.200
    cases = [
        _case(_COHERE, "webgpu", incumbent),
        _case(_COHERE, "cpu", incumbent * factor),
    ]

    assert measured_fastest_devices(cases) == {_COHERE: expected}


def test_the_incumbent_is_the_first_measured_device_of_the_auto_chain():
    """`auto` tries WebGPU, then DirectML, then CPU. With WebGPU not measured
    the thing a preference would have to beat is DirectML, not CPU."""
    cases = [_case(_COHERE, "dml", 0.30), _case(_COHERE, "cpu", 0.10)]

    assert measured_fastest_devices(cases) == {_COHERE: "cpu"}

    # The same two numbers the other way round leave the chain alone.
    swapped = [_case(_COHERE, "dml", 0.10), _case(_COHERE, "cpu", 0.30)]

    assert measured_fastest_devices(swapped) == {_COHERE: "dml"}


def test_one_device_says_nothing_about_the_others():
    """A run on `auto` alone measures one device and cannot compare anything,
    which is why the note tells the user to pick the comparison target."""
    assert measured_fastest_devices([_case(_COHERE, "cpu", 0.10)]) == {}
    assert measured_fastest_devices([]) == {}


def test_the_same_device_measured_twice_is_still_one_device():
    """ "All explicit targets" and a GPU comparison can both resolve onto CPU on
    a machine with no usable GPU, and two CPU rows are not a comparison."""
    cases = [_case(_COHERE, "cpu", 0.30), _case(_COHERE, "cpu", 0.10)]

    assert measured_fastest_devices(cases) == {}


def test_the_lowest_measurement_of_a_device_is_the_one_kept():
    """Several runs of one device (a GPU busy on the first pass, a cold cache)
    should be judged by what the device can do, not by its worst attempt."""
    cases = [
        _case(_COHERE, "webgpu", 0.30),
        _case(_COHERE, "webgpu", 0.05),
        _case(_COHERE, "cpu", 0.10),
    ]

    assert measured_fastest_devices(cases) == {_COHERE: "webgpu"}


def test_a_failed_case_never_decides_a_device():
    """An error case stores the *requested* target, not a resolved device, and
    it measured nothing -- so counting it would both invent a comparison and
    read the wrong device name."""
    cases = [
        _case(_COHERE, "webgpu", error="WebGPU session failed"),
        _case(_COHERE, "cpu", 0.10),
    ]

    assert measured_fastest_devices(cases) == {}


@pytest.mark.parametrize(
    ("label", "rtfs"),
    [
        ("no runs at all", ()),
        ("not a number", (math.nan,)),
        ("infinite", (math.inf,)),
        ("zero", (0.0,)),
        ("negative", (-0.5,)),
    ],
)
def test_a_case_without_a_usable_real_time_factor_is_not_a_measurement(label, rtfs):
    cases = [_case(_COHERE, "webgpu", *rtfs), _case(_COHERE, "cpu", 0.10)]

    assert measured_fastest_devices(cases) == {}, label


def test_nemotron_is_measured_on_the_two_devices_it_has():
    cases = [_case(_NEMOTRON, "dml", 0.30), _case(_NEMOTRON, "cpu", 0.10)]

    assert measured_fastest_devices(cases) == {_NEMOTRON: "cpu"}


def test_a_device_a_models_runtime_cannot_reach_is_not_a_measurement():
    """ORT GenAI has no WebGPU provider. A row claiming one can only come from
    a hand-edited history, and storing it would be inert -- worse, it would
    count as the second device and turn a one-device run into a decision."""
    cases = [_case(_NEMOTRON, "webgpu", 0.05), _case(_NEMOTRON, "cpu", 0.10)]

    assert measured_fastest_devices(cases) == {}


@pytest.mark.parametrize(
    "model", ["large-v3-turbo", "parakeet-tdt-0.6b-v3", "fluid-speech-pro"]
)
def test_a_model_whose_runtime_takes_no_device_is_skipped(model):
    """faster-whisper picks its own device and onnx-asr is CPU-only, so there
    is no `auto` chain for a preference to reorder."""
    cases = [_case(model, "cpu", 0.30), _case(model, "auto", 0.10)]

    assert measured_fastest_devices(cases) == {}


def test_every_measured_model_of_one_run_gets_its_own_answer():
    """One run measures several models, and they disagree: the Granite encoder
    runs on the GPU where Cohere's does not."""
    cases = [
        _case(_COHERE, "webgpu", 0.30),
        _case(_COHERE, "cpu", 0.10),
        _case(_GRANITE, "webgpu", 0.10),
        _case(_GRANITE, "cpu", 0.90),
        _case("large-v3-turbo", "auto", 0.15),
    ]

    assert measured_fastest_devices(cases) == {_COHERE: "cpu", _GRANITE: "webgpu"}


@pytest.mark.parametrize(
    ("label", "cases"),
    [
        ("an empty model name", [_case("", "cpu", 0.1), _case("", "webgpu", 0.2)]),
        (
            "an empty device name",
            [_case(_COHERE, "", 0.1), _case(_COHERE, "webgpu", 0.2)],
        ),
        (
            "a device nothing resolves to",
            [_case(_COHERE, "cuda", 0.1), _case(_COHERE, "webgpu", 0.2)],
        ),
    ],
)
def test_a_name_nothing_recognises_costs_that_row_and_nothing_else(label, cases):
    """The cases also come back from a history file a user can edit, and this
    result is written into `settings.json` -- so an unrecognised name must be
    dropped rather than stored or raised."""
    assert measured_fastest_devices(cases) == {}, label


def test_a_device_name_is_read_the_way_every_other_device_value_is():
    """Stripped and lower-cased, like the settings field and the runner's own
    argument: a history file holding "CPU" describes the same run."""
    cases = [_case(_COHERE, " CPU ", 0.10), _case(_COHERE, "webgpu", 0.30)]

    assert measured_fastest_devices(cases) == {_COHERE: "cpu"}


def test_the_device_auto_starts_with_today_is_what_the_next_run_has_to_beat():
    """Run 1 moved `auto` to DirectML because it was 15% quicker. Run 2 measures
    it 5% quicker: still ahead, but inside the band. Judged against the default
    first device, that run moved `auto` back to WebGPU -- towards the device its
    own numbers called slower -- and cost a model reload for it. The threshold
    exists to keep what `auto` does today unless something is clearly faster,
    and what it does today is the stored device."""
    cases = [_case(_COHERE, "webgpu", 1.00), _case(_COHERE, "dml", 0.95)]

    assert measured_fastest_devices(cases) == {_COHERE: "webgpu"}
    assert measured_fastest_devices(cases, {_COHERE: "dml"}) == {_COHERE: "dml"}

    # It protects the stored device from noise, not from a clearly faster one.
    clearly = [_case(_COHERE, "webgpu", 0.80), _case(_COHERE, "dml", 1.00)]
    assert measured_fastest_devices(clearly, {_COHERE: "dml"}) == {_COHERE: "webgpu"}

    # A stored device this run never measured has nothing to defend with, and
    # one nothing recognises is no incumbent at all.
    without = [_case(_COHERE, "webgpu", 1.00), _case(_COHERE, "cpu", 0.95)]
    assert measured_fastest_devices(without, {_COHERE: "dml"}) == {_COHERE: "webgpu"}
    assert measured_fastest_devices(without, {_COHERE: "cuda"}) == {_COHERE: "webgpu"}
    assert measured_fastest_devices(without, {_GRANITE: "cpu"}) == {_COHERE: "webgpu"}


def test_a_comparison_that_measured_one_device_is_reported_as_such():
    """On a machine whose GPU targets all fail, "GPU + CPU comparison" ends with
    one error case and one CPU case. That is no comparison, so nothing is
    stored -- and the user who was told to run exactly this has to learn why
    nothing changed."""
    gpu_failed = [
        _case(_COHERE, "gpu", error="No GPU device could load the model"),
        _case(_COHERE, "cpu", 0.10),
    ]
    assert measured_fastest_devices(gpu_failed) == {}
    assert uncomparable_device_models(gpu_failed) == {_COHERE: ("cpu",)}

    # Two targets that resolved onto one device are one device as well.
    same_device = [_case(_COHERE, "webgpu", 0.10), _case(_COHERE, "webgpu", 0.11)]
    assert uncomparable_device_models(same_device) == {_COHERE: ("webgpu",)}

    nothing_worked = [
        _case(_COHERE, "gpu", error="failed"),
        _case(_COHERE, "cpu", error="failed"),
    ]
    assert uncomparable_device_models(nothing_worked) == {_COHERE: ()}


def test_a_run_that_never_asked_for_a_comparison_is_not_reported():
    """One target per model is the ordinary `auto` run; saying "only WebGPU
    could be measured" about it would answer a question nobody asked. A model
    that was compared, and one whose runtime takes no device, are not
    "uncomparable" either."""
    assert uncomparable_device_models([_case(_COHERE, "webgpu", 0.10)]) == {}
    assert uncomparable_device_models([]) == {}
    compared = [_case(_COHERE, "webgpu", 0.30), _case(_COHERE, "cpu", 0.10)]
    assert uncomparable_device_models(compared) == {}
    no_device = [
        _case("large-v3-turbo", "cpu", 0.30),
        _case("large-v3-turbo", "auto", 0.10),
    ]
    assert uncomparable_device_models(no_device) == {}


def test_fluid_speech_pro_is_benchmarked_once_on_the_cpu_like_parakeet(
    monkeypatch, tmp_path
):
    """Fluid Speech Pro runs on onnx-asr, which takes no execution device, so "all
    targets" must not turn it into three cases measuring the same CPU run
    under three names -- and the runner has to hand it to the onnx-asr case,
    not report an unknown runtime."""
    from stt_app import local_benchmark
    from stt_app.config import (
        DEVICE_AWARE_LOCAL_MODELS,
        FLUID_SPEECH_PRO_MODEL_SIZE,
        PARAKEET_MODEL_SIZE,
    )

    assert FLUID_SPEECH_PRO_MODEL_SIZE not in DEVICE_AWARE_LOCAL_MODELS
    planned = local_benchmark.planned_benchmark_cases(
        [PARAKEET_MODEL_SIZE, FLUID_SPEECH_PRO_MODEL_SIZE], "all", "auto", "int8"
    )
    assert [
        (case.model, case.device_target, case.display_compute_type) for case in planned
    ] == [
        (PARAKEET_MODEL_SIZE, "auto", "onnx-int8"),
        (FLUID_SPEECH_PRO_MODEL_SIZE, "auto", "onnx-int8"),
    ]

    handed_over: list[str] = []

    def fake_onnx_case(*, model_name, device, **_kwargs):
        handed_over.append(model_name)
        return BenchmarkCase(
            model=model_name,
            device=device,
            compute_type="onnx-int8",
            download_seconds=0.0,
            load_seconds=1.0,
            runs=[],
        )

    monkeypatch.setattr(local_benchmark, "_run_onnx_case", fake_onnx_case)
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"")
    cases = local_benchmark.run_benchmark_cases(
        audio_path=audio,
        model_names=[FLUID_SPEECH_PRO_MODEL_SIZE],
        webgpu_devices="all",
    )

    assert handed_over == [FLUID_SPEECH_PRO_MODEL_SIZE]
    assert [case.error for case in cases] == [None]


def test_a_compute_type_shows_one_name():
    """CTranslate2 names int8 more exactly (int8_float32 on a CPU,
    int8_float16 on a GPU): the request's name is shown. A type that really
    differs shows what ran."""
    from stt_app.local_benchmark import benchmark_compute_type_label

    assert benchmark_compute_type_label("int8", "int8_float32") == "int8"
    assert benchmark_compute_type_label("int8", "int8_float16") == "int8"
    assert benchmark_compute_type_label("float16", "float32") == "float32"
    assert benchmark_compute_type_label("onnx-q4", "onnx-q4") == "onnx-q4"
    # A run stored before the request was recorded shows what it stored.
    assert benchmark_compute_type_label("", "int8") == "int8"
    assert benchmark_compute_type_label("int8", "") == "int8"


@pytest.mark.parametrize(
    ("requested", "device", "requested_compute", "compute", "note"),
    [
        ("auto", "cpu", "int8", "int8_float32", ""),
        ("gpu", "webgpu", "onnx-q4", "onnx-q4", ""),
        ("webgpu", "mixed", "onnx-q4", "onnx-q4", ""),
        ("", "auto", "", "int8", ""),
        ("webgpu", "cpu", "onnx-q4", "onnx-q4", "asked for webgpu, ran on cpu"),
        ("gpu", "cpu", "onnx-q4", "onnx-q4", "asked for gpu, ran on cpu"),
        ("auto", "cpu", "float16", "float32", "asked for float16, ran as float32"),
    ],
)
def test_only_an_explicit_request_that_was_not_honoured_gets_a_note(
    requested, device, requested_compute, compute, note
):
    from stt_app.local_benchmark import benchmark_request_note

    case = _case(_COHERE, device, 0.1)
    case.requested_device = requested
    case.requested_compute_type = requested_compute
    case.compute_type = compute

    assert benchmark_request_note(case) == note


def test_every_case_records_what_was_asked_for_and_the_cpu_clock(monkeypatch, tmp_path):
    """The runner stamps each case with the request it carried out, whichever
    runtime measured it, including a case that failed before it measured
    anything; the clock only on a finished case, so a failure's few seconds
    cannot move the run's figure."""
    from stt_app import local_benchmark
    from stt_app.benchmark_environment import CpuClockReading

    readings = iter(
        [CpuClockReading(5200.0, 4701.0, 3.0), CpuClockReading(5400.0, 4701.0, 1.2)]
    )

    class _FakeMonitor:
        def __init__(self) -> None:
            self.closed = False
            self.begun = 0

        def begin(self) -> None:
            self.begun += 1

        def end(self) -> CpuClockReading:
            return next(readings)

        def close(self) -> None:
            self.closed = True

    monitor = _FakeMonitor()
    monkeypatch.setattr(local_benchmark, "open_cpu_clock_monitor", lambda: monitor)

    def fake_whisper_case(*, model_name, device, compute_type, **_kwargs):
        return BenchmarkCase(
            model=model_name,
            device="cpu",
            compute_type="float32",
            download_seconds=0.0,
            load_seconds=1.0,
            runs=[],
        )

    def failing_onnx_case(**_kwargs):
        raise RuntimeError("WebGPU session failed")

    monkeypatch.setattr(local_benchmark, "_run_case", fake_whisper_case)
    monkeypatch.setattr(local_benchmark, "_run_webgpu_case", failing_onnx_case)
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"")

    whisper, cohere = local_benchmark.run_benchmark_cases(
        audio_path=audio,
        model_names=["large-v3-turbo", _COHERE],
        compute_type="float16",
        webgpu_devices="webgpu",
    )

    assert (whisper.requested_device, whisper.device) == ("auto", "cpu")
    assert (whisper.requested_compute_type, whisper.compute_type) == (
        "float16",
        "float32",
    )
    assert whisper.cpu_clock == CpuClockReading(5200.0, 4701.0, 3.0)
    assert cohere.error == "WebGPU session failed"
    assert (cohere.requested_device, cohere.device) == ("webgpu", "")
    assert cohere.compute_type == ""
    assert cohere.cpu_clock == CpuClockReading()
    assert monitor.begun == 2
    assert monitor.closed


def test_a_case_round_trips_its_request_and_clock_and_old_cases_still_load():
    from dataclasses import asdict

    from stt_app.benchmark_environment import CpuClockReading
    from stt_app.local_benchmark import _case_from_dict

    case = _case(_COHERE, "cpu", 0.1)
    case.requested_device = "auto"
    case.requested_compute_type = "onnx-q4"
    case.cpu_clock = CpuClockReading(5200.0, 4701.0, 3.0)

    assert _case_from_dict(asdict(case)) == case

    old = asdict(_case(_COHERE, "webgpu", 0.1))
    for key in ("requested_device", "requested_compute_type", "cpu_clock"):
        old.pop(key)
    loaded = _case_from_dict(old)
    assert loaded.requested_device == ""
    assert loaded.cpu_clock == CpuClockReading()


def test_whisper_records_the_device_and_compute_type_ctranslate2_resolved(
    monkeypatch, tmp_path
):
    """CTranslate2 turns `auto` into a device and a compute type the device
    lacks (float16 on a CPU) into one it has; the case records those."""
    import sys
    import types

    from stt_app import local_benchmark
    from stt_app.transcriber import local_faster_whisper

    class _Inner:
        device = "cpu"
        compute_type = "float32"

    class _FakeWhisperModel:
        def __init__(self, *_args, **_kwargs) -> None:
            self.model = _Inner()

    fake_module = types.ModuleType("faster_whisper")
    fake_module.WhisperModel = _FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_module)
    monkeypatch.setattr(
        local_faster_whisper, "resolve_cached_whisper_snapshot", lambda *_a: tmp_path
    )
    monkeypatch.setattr(
        local_benchmark.local_runtime_support, "unavailable_reason", lambda _m: None
    )

    case = local_benchmark._run_case(
        audio_path=tmp_path / "clip.wav",
        model_name="large-v3-turbo",
        device="auto",
        compute_type="float16",
        runs=0,
        beam_size=1,
        language=None,
        vad_filter=False,
        warmup=False,
        threads=0,
    )

    assert (case.device, case.compute_type) == ("cpu", "float32")


@pytest.mark.parametrize(
    ("model", "target", "cuda_driver", "genai", "expected"),
    [
        # CPU-only runtimes run on the CPU whatever was asked.
        ("parakeet-tdt-0.6b-v3", "auto", False, (), "cpu"),
        ("fluid-speech-pro", "auto", True, (), "cpu"),
        ("granite-5.0-470m-turboctc-multi", "auto", True, (), "cpu"),
        # CTranslate2's `auto` is CUDA only with an NVIDIA driver, else the CPU.
        ("large-v3-turbo", "auto", False, (), "cpu"),
        ("large-v3-turbo", "auto", True, (), "auto"),
        ("large-v3-turbo", "cpu", True, (), "cpu"),
        # ORT GenAI's CPU-only build cannot load DirectML.
        (_NEMOTRON, "auto", False, ("onnxruntime-genai",), "cpu"),
        (
            _NEMOTRON,
            "auto",
            False,
            ("onnxruntime-genai", "onnxruntime-genai-directml"),
            "auto",
        ),
        # Which packages are installed is unknown (a frozen build without
        # metadata): unknown stays `auto`.
        (_NEMOTRON, "auto", False, (), "auto"),
        (_NEMOTRON, "dml", False, ("onnxruntime-genai",), "dml"),
        # Whether WebGPU or DirectML loads is only known after loading.
        (_COHERE, "auto", False, (), "auto"),
        (_COHERE, "gpu", False, (), "gpu"),
    ],
)
def test_the_device_a_case_will_run_on_is_named_when_it_is_known_before_loading(
    monkeypatch, model, target, cuda_driver, genai, expected
):
    from stt_app import local_runtime_support

    monkeypatch.setattr(
        local_runtime_support, "_cuda_driver_installed", lambda: cuda_driver
    )
    monkeypatch.setattr(
        local_runtime_support, "_installed_distributions", lambda _names: set(genai)
    )

    assert local_runtime_support.expected_device(model, target) == expected


def test_the_plan_carries_the_expected_device(monkeypatch):
    from stt_app import local_benchmark, local_runtime_support

    monkeypatch.setattr(local_runtime_support, "_cuda_driver_installed", lambda: False)

    planned = local_benchmark.planned_benchmark_cases(
        ["large-v3-turbo", _COHERE, "parakeet-tdt-0.6b-v3"], "auto", "auto", "int8"
    )

    assert [(case.device_target, case.expected_device) for case in planned] == [
        ("auto", "cpu"),
        ("auto", "auto"),
        ("auto", "cpu"),
    ]
