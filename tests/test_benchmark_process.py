from __future__ import annotations

import csv
import io
import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from stt_app import benchmark_process, benchmark_worker, local_benchmark
from stt_app.benchmark_environment import CpuClockMonitor
from stt_app.benchmark_history import (
    BenchmarkHistoryEntry,
    BenchmarkHistoryStore,
    BenchmarkOptions,
    export_benchmark_entry,
)
from stt_app.local_benchmark import BenchmarkCancelled, BenchmarkCase, BenchmarkRun
from stt_app.settings_dialog_benchmark import (
    _benchmark_plan_done_status,
    _benchmark_result_row_values,
)


def _sample_audio() -> str:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    sample = root / "samples" / "benchmark_sample.wav"
    return str(sample if sample.is_file() else root / "nonexistent.wav")


# --- Worker event emission (in-process, no subprocess) ---------------------


def test_worker_emits_progress_case_and_done(monkeypatch, capsys):
    def fake_run_benchmark_cases(**kwargs):
        kwargs["progress_callback"]("loading")
        case = BenchmarkCase(
            model="small",
            device="cpu",
            compute_type="int8",
            download_seconds=0.0,
            load_seconds=0.4,
            runs=[
                BenchmarkRun(
                    run_index=1,
                    seconds=1.0,
                    audio_duration_seconds=2.0,
                    real_time_factor=0.5,
                    transcript_chars=5,
                    transcript_words=1,
                    detected_language="en",
                    language_probability=0.9,
                )
            ],
        )
        kwargs["case_callback"](case)
        return [case]

    monkeypatch.setattr(
        benchmark_worker, "run_benchmark_cases", fake_run_benchmark_cases
    )

    exit_code = benchmark_worker.run_from_options(
        {"audio_path": "x.wav", "model_names": ["small"]}
    )
    assert exit_code == 0

    lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith(benchmark_worker.BENCHMARK_EVENT_PREFIX)
    ]
    events = [
        json.loads(line[len(benchmark_worker.BENCHMARK_EVENT_PREFIX) :])
        for line in lines
    ]
    kinds = [event["event"] for event in events]
    assert kinds == ["progress", "case", "done"]
    assert events[1]["case"]["model"] == "small"
    assert events[1]["case"]["runs"][0]["run_index"] == 1


@pytest.mark.parametrize("detail", ["worker blew up", ""])
def test_worker_emits_error_event_on_failure(monkeypatch, capsys, detail):
    def boom(**_kwargs):
        raise RuntimeError(detail)

    monkeypatch.setattr(benchmark_worker, "run_benchmark_cases", boom)

    exit_code = benchmark_worker.run_from_options(
        {"audio_path": "x.wav", "model_names": ["small"]}
    )
    assert exit_code == 1
    lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith(benchmark_worker.BENCHMARK_EVENT_PREFIX)
    ]
    events = [
        json.loads(line[len(benchmark_worker.BENCHMARK_EVENT_PREFIX) :])
        for line in lines
    ]
    assert events == [{"event": "error", "message": detail or "RuntimeError"}]


@pytest.mark.parametrize("detail", ["model load failed", "", "  "])
def test_runtime_failure_stays_failed_through_worker_history_and_export(
    monkeypatch, capsys, tmp_path, detail
):
    def fail(**_kwargs):
        raise RuntimeError(detail)

    monkeypatch.setattr(local_benchmark, "_run_case", fail)
    monkeypatch.setattr(
        local_benchmark, "open_cpu_clock_monitor", lambda: CpuClockMonitor(None)
    )
    options = {"audio_path": "x.wav", "model_names": ["large-v3-turbo"]}
    assert benchmark_worker.run_from_options(options) == 0
    events = [
        json.loads(line.removeprefix(benchmark_worker.BENCHMARK_EVENT_PREFIX))
        for line in capsys.readouterr().out.splitlines()
        if line.startswith(benchmark_worker.BENCHMARK_EVENT_PREFIX)
    ]
    case = benchmark_process._case_from_event(
        next(event for event in events if event["event"] == "case")
    )
    expected_error = detail.strip() or "RuntimeError"
    assert case.error == expected_error
    assert (case.device, case.compute_type) == ("", "")
    assert (case.requested_device, case.requested_compute_type) == ("auto", "int8")

    path = tmp_path / "benchmark_history.json"
    BenchmarkHistoryStore(path).add_entry(
        BenchmarkHistoryEntry.new(
            status="completed_with_errors",
            summary="Failed case",
            options=BenchmarkOptions.from_dict(options),
            cases=[case],
        )
    )
    (entry,) = BenchmarkHistoryStore(path).recent_entries()
    (case,) = entry.cases
    assert case.error == expected_error
    row = _benchmark_result_row_values(0, case)
    assert (row[2], row[3], row[-1]) == ("", "", "Error")
    assert _benchmark_plan_done_status(case) == f"Failed: {expected_error}"

    export = tmp_path / "benchmark.csv"
    export_benchmark_entry(export, entry)
    (row,) = csv.DictReader(export.read_text(encoding="utf-8").splitlines())
    assert (row["case_status"], row["error"]) == ("error", expected_error)
    assert (row["device_used"], row["compute_type_used"]) == ("", "")


def test_worker_reports_a_missing_cohere_model_without_downloading(monkeypatch, capsys):
    from stt_app.transcriber import local_webgpu_asr

    model = "cohere-transcribe-2.0-nano"
    downloads = []
    runtime = local_webgpu_asr.LocalOnnxWebGpuTranscriber
    monkeypatch.setattr(runtime, "_node_executable", lambda _self: "node")
    monkeypatch.setattr(runtime, "_runner_file", lambda _self: Path("runner.mjs"))
    monkeypatch.setattr(
        local_webgpu_asr, "resolve_cached_webgpu_model_path", lambda *_args: None
    )
    monkeypatch.setattr(
        local_webgpu_asr,
        "run_coordinated_download",
        lambda *_a, **_kw: downloads.append(model),
    )
    monkeypatch.setattr(
        local_benchmark, "open_cpu_clock_monitor", lambda: CpuClockMonitor(None)
    )

    assert benchmark_worker.run_from_options({"model_names": [model]}) == 0

    events = [
        json.loads(line.removeprefix(benchmark_worker.BENCHMARK_EVENT_PREFIX))
        for line in capsys.readouterr().out.splitlines()
        if line.startswith(benchmark_worker.BENCHMARK_EVENT_PREFIX)
    ]
    case = next(event["case"] for event in events if event["event"] == "case")
    assert not downloads
    assert case["model"] == model
    assert "not cached locally" in case["error"]
    assert events[-1]["event"] == "done"


def test_worker_refuses_whisper_snapshot_after_tokenizer_disappears(
    monkeypatch, tmp_path, capsys
):
    from stt_app.transcriber import local_faster_whisper

    model = "large-v3-turbo"
    cache = tmp_path / "cache"
    snapshot = cache / "snapshots" / "revision"
    snapshot.mkdir(parents=True)
    for name in (
        "config.json",
        "model.bin",
        "vocabulary.json",
        "preprocessor_config.json",
    ):
        (snapshot / name).write_bytes(b"dummy")
    tokenizer = snapshot / "tokenizer.json"
    tokenizer.write_bytes(b"dummy")
    monkeypatch.setattr(
        local_faster_whisper, "download_destination_dir", lambda *_a: cache
    )
    monkeypatch.setattr(
        local_benchmark.local_runtime_support, "unavailable_reason", lambda _m: None
    )
    monkeypatch.setattr(
        local_benchmark, "open_cpu_clock_monitor", lambda: CpuClockMonitor(None)
    )
    loads = []
    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(
            WhisperModel=lambda *args, **kwargs: loads.append((args, kwargs))
        ),
    )

    assert local_faster_whisper.resolve_cached_whisper_snapshot(model) == snapshot
    tokenizer.unlink()
    assert benchmark_worker.run_from_options({"model_names": [model]}) == 0

    events = [
        json.loads(line.removeprefix(benchmark_worker.BENCHMARK_EVENT_PREFIX))
        for line in capsys.readouterr().out.splitlines()
        if line.startswith(benchmark_worker.BENCHMARK_EVENT_PREFIX)
    ]
    case = next(event["case"] for event in events if event["event"] == "case")
    assert not loads
    assert case["model"] == model
    assert "not cached locally" in case["error"]
    assert events[-1]["event"] == "done"


def test_worker_parses_explicit_string_booleans(monkeypatch, capsys):
    captured = {}

    def fake_run_benchmark_cases(**kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(
        benchmark_worker, "run_benchmark_cases", fake_run_benchmark_cases
    )

    assert (
        benchmark_worker.run_from_options(
            {
                "audio_path": "x.wav",
                "model_names": ["small"],
                "vad_filter": "false",
                "warmup": "true",
            }
        )
        == 0
    )

    assert captured["vad_filter"] is False
    assert captured["warmup"] is True
    _ = capsys.readouterr()


# --- Event stream parsing --------------------------------------------------


def test_pump_events_ignores_non_prefixed_lines():
    class _Stream:
        def __init__(self, lines):
            self._lines = lines

        def __iter__(self):
            return iter(self._lines)

    stream = _Stream(
        [
            "faster-whisper noise on stdout\n",
            f"{benchmark_worker.BENCHMARK_EVENT_PREFIX}"
            + json.dumps({"event": "progress", "text": "hi"})
            + "\n",
            "garbage\n",
            f"{benchmark_worker.BENCHMARK_EVENT_PREFIX}not-json\n",
            f"{benchmark_worker.BENCHMARK_EVENT_PREFIX}"
            + json.dumps({"event": "done"})
            + "\n",
        ]
    )
    events: queue.Queue = queue.Queue()
    benchmark_process._pump_events(stream, events)

    collected = []
    while True:
        item = events.get_nowait()
        if item is benchmark_process._EOF:
            break
        collected.append(item)
    assert [event["event"] for event in collected] == ["progress", "done"]


# --- Command building ------------------------------------------------------


class _FakeProcess:
    def __init__(self, stdout_lines, *, return_code=None, stderr_lines=()):
        self.stdout = iter(stdout_lines)
        self.stderr = iter(stderr_lines)
        self.return_code = return_code
        self.pid = 1234
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.return_code

    def wait(self, timeout=None):
        if self.return_code is None:
            raise subprocess.TimeoutExpired("benchmark", timeout)
        return self.return_code

    def terminate(self):
        self.terminated = True
        self.return_code = -15

    def kill(self):
        self.killed = True
        self.return_code = -9


def _event_line(event):
    return f"{benchmark_worker.BENCHMARK_EVENT_PREFIX}{json.dumps(event)}\n"


def _case_payload():
    return {
        "model": "small",
        "device": "cpu",
        "compute_type": "int8",
        "download_seconds": 0.0,
        "load_seconds": 0.1,
        "runs": [],
    }


def test_stream_cleanup_runs_when_callback_raises(monkeypatch, tmp_path):
    process = _FakeProcess([_event_line({"event": "progress", "text": "loading"})])
    monkeypatch.setattr(
        benchmark_process, "start_benchmark_process", lambda _p: process
    )
    monkeypatch.setattr(
        benchmark_process, "_terminate_process_tree", lambda p: p.terminate()
    )

    with pytest.raises(RuntimeError, match="callback failed"):
        benchmark_process._stream_benchmark_process(
            tmp_path / "options.json",
            progress_callback=lambda _text: (_ for _ in ()).throw(
                RuntimeError("callback failed")
            ),
            case_callback=None,
            cancel_check=None,
        )

    assert process.terminated is True


def test_nonzero_exit_is_error_even_after_streamed_case(monkeypatch, tmp_path):
    process = _FakeProcess(
        [_event_line({"event": "case", "case": _case_payload()})],
        return_code=7,
    )
    monkeypatch.setattr(
        benchmark_process, "start_benchmark_process", lambda _p: process
    )

    with pytest.raises(RuntimeError, match=r"code 7.*1 completed case"):
        benchmark_process._stream_benchmark_process(
            tmp_path / "options.json",
            progress_callback=None,
            case_callback=None,
            cancel_check=None,
        )


@pytest.mark.parametrize(
    ("done", "return_code", "message"),
    [
        (False, 0, "without reporting completion"),
        (True, None, "did not exit"),
    ],
)
def test_benchmark_requires_done_and_confirmed_exit(
    monkeypatch, tmp_path, done, return_code, message
):
    lines = [_event_line({"event": "case", "case": _case_payload()})]
    if done:
        lines.append(_event_line({"event": "done"}))
    process = _FakeProcess(lines, return_code=return_code)
    monkeypatch.setattr(
        benchmark_process, "start_benchmark_process", lambda _p: process
    )
    monkeypatch.setattr(benchmark_process, "_terminate_process_tree", lambda _p: None)
    delivered = []

    with pytest.raises(RuntimeError, match=message):
        benchmark_process._stream_benchmark_process(
            tmp_path / "options.json",
            progress_callback=None,
            case_callback=delivered.append,
            cancel_check=None,
        )

    assert [case.model for case in delivered] == ["small"]


def _event_bytes(**payload) -> bytes:
    line = benchmark_worker.BENCHMARK_EVENT_PREFIX + json.dumps(payload) + "\n"
    return line.encode("utf-8")


def test_one_undecodable_byte_does_not_discard_the_rest_of_the_run():
    """A library writing bytes cp1252 cannot represent must not end the stream.

    `text=True` alone gives cp1252/strict on Windows, and 0x81 is undefined
    there. The decode raised inside the reader thread, its `finally` pushed
    the EOF sentinel, and the parent stopped reading, killed the worker and
    reported the run as a failure -- discarding every case already measured.
    """
    raw = (
        # U+0441 encodes to 0xD1 0x81 in UTF-8, and 0x81 is one of the five
        # bytes cp1252 leaves undefined. A Cyrillic profile name in a path
        # printed by a library is enough to produce it.
        "noise from a library \N{CYRILLIC SMALL LETTER ES}\n".encode()
        + _event_bytes(event="progress", text="hi")
        + _event_bytes(event="done")
    )

    strict = io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252", errors="strict")
    strict_events: queue.Queue = queue.Queue()
    with pytest.raises(UnicodeDecodeError):
        benchmark_process._pump_events(strict, strict_events)

    tolerant = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="replace")
    events: queue.Queue = queue.Queue()
    benchmark_process._pump_events(tolerant, events)

    collected = []
    while True:
        item = events.get_nowait()
        if item is benchmark_process._EOF:
            break
        collected.append(item)
    assert collected == [
        {"event": "progress", "text": "hi"},
        {"event": "done"},
    ]


def test_the_benchmark_child_uses_utf8_and_offline_hub(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")
    monkeypatch.setattr(benchmark_process, "_repo_root", lambda: tmp_path)
    monkeypatch.setattr(
        benchmark_process,
        "benchmark_command",
        lambda _path, _env: ["python", "worker"],
    )
    monkeypatch.setattr(
        benchmark_process.subprocess,
        "Popen",
        lambda *args, **kwargs: captured.update(args=args, kwargs=kwargs) or object(),
    )

    benchmark_process.start_benchmark_process(tmp_path / "options.json")

    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["errors"] == "replace"
    assert captured["kwargs"]["env"]["PYTHONIOENCODING"] == "utf-8"
    assert captured["kwargs"]["env"]["HF_HUB_OFFLINE"] == "1"


def test_start_process_creates_posix_process_group(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(benchmark_process, "_repo_root", lambda: tmp_path)
    monkeypatch.setattr(benchmark_process.os, "name", "posix")
    monkeypatch.setattr(
        benchmark_process,
        "benchmark_command",
        lambda _path, _env: ["python", "worker"],
    )
    monkeypatch.setattr(
        benchmark_process.subprocess,
        "Popen",
        lambda *args, **kwargs: captured.update(args=args, kwargs=kwargs) or object(),
    )

    benchmark_process.start_benchmark_process(tmp_path / "options.json")

    assert captured["kwargs"]["start_new_session"] is True


# --- Command building ------------------------------------------------------


def test_benchmark_command_uses_module_in_source_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(benchmark_process.sys, "frozen", False, raising=False)
    env: dict[str, str] = {}
    options_path = tmp_path / "options.json"
    command = benchmark_process.benchmark_command(options_path, env)

    assert command[1:3] == ["-m", "stt_app.benchmark_worker"]
    assert command[-2:] == ["--options", str(options_path)]
    # The package source dir is put on PYTHONPATH so the child can import stt_app.
    assert env["PYTHONPATH"].startswith(str(benchmark_process._package_source_dir()))


def test_benchmark_command_uses_worker_arg_when_frozen(monkeypatch, tmp_path):
    monkeypatch.setattr(benchmark_process.sys, "frozen", True, raising=False)
    command = benchmark_process.benchmark_command(tmp_path / "options.json", {})
    assert benchmark_process.BENCHMARK_WORKER_ARG in command


# --- Full subprocess round-trip -------------------------------------------


def test_run_benchmark_cases_streams_unknown_model_case_from_subprocess():
    progress: list[str] = []
    cases: list[BenchmarkCase] = []

    result = benchmark_process.run_benchmark_cases(
        audio_path=_sample_audio(),
        model_names=["future-local-model"],
        progress_callback=progress.append,
        case_callback=cases.append,
    )

    assert len(result) == 1
    assert "Benchmark runtime" in (result[0].error or "")
    assert len(cases) == 1
    assert cases[0].model == "future-local-model"
    assert progress  # at least the per-case progress line


def test_run_benchmark_cases_raises_when_canceled_immediately():
    with pytest.raises(BenchmarkCancelled):
        benchmark_process.run_benchmark_cases(
            audio_path=_sample_audio(),
            model_names=["future-local-model"],
            cancel_check=lambda: True,
        )


def test_a_cancel_hands_over_the_cases_the_child_already_reported(monkeypatch):
    """A finished case is a measurement; discarded, the plan called it Skipped.

    The reader thread had queued the case before the cancel was seen, and
    the loop broke on the cancel without looking at the queue again.
    """
    pumped = threading.Event()
    case_payload = {
        "model": "small",
        "device": "cpu",
        "compute_type": "int8",
        "download_seconds": 0.0,
        "load_seconds": 0.2,
        "runs": [
            {
                "run_index": 1,
                "seconds": 1.0,
                "audio_duration_seconds": 24.0,
                "real_time_factor": 0.043,
                "transcript_chars": 5,
                "transcript_words": 1,
                "detected_language": "de",
                "language_probability": 0.9,
                "transcript": "hallo",
            }
        ],
        "error": None,
        "runtime_details": "",
    }
    case_line = benchmark_process.BENCHMARK_EVENT_PREFIX + json.dumps(
        {"event": "case", "case": case_payload}
    )

    def stdout_lines():
        yield case_line + "\n"
        # Resumed only once the reader has queued the line above.
        pumped.set()

    class FakeProcess:
        pid = 4242
        stdout = stdout_lines()
        stderr = iter(())

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(
        benchmark_process, "start_benchmark_process", lambda _path: FakeProcess()
    )
    delivered: list[BenchmarkCase] = []

    def canceled() -> bool:
        assert pumped.wait(5.0), "the reader never queued the case"
        return True

    with pytest.raises(BenchmarkCancelled):
        benchmark_process._stream_benchmark_process(
            Path("unused-options.json"),
            progress_callback=None,
            case_callback=delivered.append,
            cancel_check=canceled,
        )

    assert [case.model for case in delivered] == ["small"]
    assert delivered[0].runs[0].real_time_factor == 0.043


def _fake_child(lines, *, exit_code: int | None = 0):
    """A child whose stdout is the generator given; `poll()` says it is gone."""

    class FakeProcess:
        pid = 4242
        stdout = lines
        stderr = iter(())

        def poll(self):
            return exit_code

        def wait(self, timeout=None):
            return exit_code

    return FakeProcess()


def _case_event_line(model: str, payload=None) -> str:
    case_payload = {
        "model": model,
        "device": "cpu",
        "compute_type": "int8",
        "download_seconds": 0.0,
        "load_seconds": 0.2,
        "runs": [
            {
                "run_index": 1,
                "seconds": 1.0,
                "audio_duration_seconds": 24.0,
                "real_time_factor": 0.043,
                "transcript_chars": 5,
                "transcript_words": 1,
                "detected_language": "de",
                "language_probability": 0.9,
                "transcript": "hallo",
            }
        ],
        "error": None,
        "runtime_details": "",
    }
    return benchmark_process.BENCHMARK_EVENT_PREFIX + json.dumps(
        {"event": "case", "case": case_payload if payload is None else payload}
    )


def test_a_cancel_reads_a_case_the_child_wrote_in_the_same_instant(monkeypatch):
    """The child had written the case, the reader thread had not queued it
    yet, and the drain read only the queue: at the coincident instant the
    measurement was lost more often than not (58-63% over 400 trials) and
    the plan called the case Skipped. The cancel ends the child first, so
    its stdout closes, and reads to that end.
    """
    cancel_seen = threading.Event()
    terminated = threading.Event()

    def stdout_lines():
        # The line reaches the reader only after the cancel check has said yes.
        assert cancel_seen.wait(5.0), "the cancel check never ran"
        yield _case_event_line("small") + "\n"
        # The pipe closes only once the child is gone.
        terminated.wait(5.0)

    monkeypatch.setattr(
        benchmark_process,
        "start_benchmark_process",
        lambda _path: _fake_child(stdout_lines(), exit_code=None),
    )
    monkeypatch.setattr(
        benchmark_process,
        "_terminate_process_tree",
        lambda _process: terminated.set(),
    )
    delivered: list[BenchmarkCase] = []

    def canceled() -> bool:
        cancel_seen.set()
        return True

    started = time.monotonic()
    with pytest.raises(BenchmarkCancelled):
        benchmark_process._stream_benchmark_process(
            Path("unused-options.json"),
            progress_callback=None,
            case_callback=delivered.append,
            cancel_check=canceled,
        )
    elapsed = time.monotonic() - started

    assert [case.model for case in delivered] == ["small"]
    assert terminated.is_set()
    # Ended first, then read to the end: without the kill the drain waits
    # out its whole bound for an EOF that never comes.
    assert elapsed < 1.0, elapsed


def test_an_error_the_child_reported_before_the_cancel_is_what_is_raised(
    monkeypatch,
):
    """The run had already failed when the user pressed Cancel; the drain
    walked past the error event and the dialog showed a clean cancel with
    the worker's reason nowhere on screen and the run stored as canceled."""
    error_line = benchmark_process.BENCHMARK_EVENT_PREFIX + json.dumps(
        {"event": "error", "message": "ONNX Runtime could not create a session"}
    )

    def stdout_lines():
        yield _case_event_line("small") + "\n"
        yield error_line + "\n"

    monkeypatch.setattr(
        benchmark_process,
        "start_benchmark_process",
        lambda _path: _fake_child(stdout_lines()),
    )
    delivered: list[BenchmarkCase] = []

    with pytest.raises(RuntimeError, match="ONNX Runtime could not create"):
        benchmark_process._stream_benchmark_process(
            Path("unused-options.json"),
            progress_callback=None,
            case_callback=delivered.append,
            cancel_check=lambda: True,
        )

    assert [case.model for case in delivered] == ["small"]


def test_a_case_event_without_a_case_is_skipped_not_fatal(monkeypatch, caplog):
    """`item.get("case") or {}` handed a number to the parser, which died on
    `.get` -- and every case the child reported after it with it."""

    def stdout_lines():
        yield _case_event_line("odd", payload=5) + "\n"
        yield _case_event_line("small") + "\n"
        yield _event_line({"event": "done"})

    monkeypatch.setattr(
        benchmark_process,
        "start_benchmark_process",
        lambda _path: _fake_child(stdout_lines()),
    )

    with caplog.at_level("WARNING", logger="stt_app.benchmark_process"):
        cases = benchmark_process._stream_benchmark_process(
            Path("unused-options.json"),
            progress_callback=None,
            case_callback=None,
            cancel_check=None,
        )

    assert [case.model for case in cases] == ["small"]
    assert "benchmark_case_event_malformed" in caplog.text


@pytest.mark.parametrize("canceled", [False, True])
def test_an_error_event_without_a_message_reads_as_the_fallback(monkeypatch, canceled):
    """`str(None)` is the word None, a non-empty string, so the
    `or "Benchmark failed."` behind it never fell through for a null
    message: the user would have read a RuntimeError saying "None". Both
    readers -- the main loop and the cancel drain -- had the same shape."""
    error_line = benchmark_process.BENCHMARK_EVENT_PREFIX + json.dumps(
        {"event": "error", "message": None}
    )

    def stdout_lines():
        yield error_line + "\n"

    monkeypatch.setattr(
        benchmark_process,
        "start_benchmark_process",
        lambda _path: _fake_child(stdout_lines()),
    )

    with pytest.raises(RuntimeError, match=r"^Benchmark failed\.$"):
        benchmark_process._stream_benchmark_process(
            Path("unused-options.json"),
            progress_callback=None,
            case_callback=None,
            cancel_check=lambda: canceled,
        )


def test_the_drain_reads_what_is_already_queued_before_it_looks_at_the_clock():
    """With the clock checked first, a deadline already past discarded a case
    and the EOF sitting in the queue, which cost nothing to read."""
    events: queue.Queue = queue.Queue()
    events.put({"event": "case", "case": _case_payload()})
    events.put(benchmark_process._EOF)
    cases: list[BenchmarkCase] = []
    delivered: list[BenchmarkCase] = []

    result = benchmark_process._deliver_reported_cases(
        events, cases, delivered.append, deadline=time.monotonic() - 1.0
    )

    assert result is None
    assert [case.model for case in cases] == ["small"]
    assert [case.model for case in delivered] == ["small"]
    assert events.empty()


@pytest.mark.parametrize("canceled", [False, True], ids=["main loop", "drain"])
def test_the_first_error_the_child_reports_is_the_one_raised(
    monkeypatch, caplog, canceled
):
    """The main loop kept the last error event and the cancel drain the
    first, so which message the user saw for one input depended on whether
    a cancel had landed before the second event -- and neither logged the
    one it dropped."""

    def stdout_lines():
        yield _event_line({"event": "error", "message": "FIRST: disk full"})
        yield _event_line({"event": "error", "message": "SECOND: model missing"})

    monkeypatch.setattr(
        benchmark_process,
        "start_benchmark_process",
        lambda _path: _fake_child(stdout_lines()),
    )

    with (
        caplog.at_level("WARNING", logger="stt_app.benchmark_process"),
        pytest.raises(RuntimeError, match=r"^FIRST: disk full$"),
    ):
        benchmark_process._stream_benchmark_process(
            Path("unused-options.json"),
            progress_callback=None,
            case_callback=None,
            cancel_check=(lambda: True) if canceled else None,
        )

    assert "benchmark_error_event_after_the_first" in caplog.text
    assert "SECOND: model missing" in caplog.text


def test_a_child_that_survives_the_kill_is_logged(monkeypatch, caplog):
    """Every arm of `_terminate_process_tree` swallows its failure, so a
    child that outlived all of them -- a kill a policy refused, a process an
    EDR holds -- was invisible: the cancel reported a clean stop over a
    worker still running (forced with a kill that ends nothing)."""
    process = _FakeProcess([])

    def _refused():
        raise PermissionError("access denied")

    process.terminate = _refused
    process.kill = _refused
    monkeypatch.setattr(
        benchmark_process.subprocess,
        "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 1),
    )

    with caplog.at_level("WARNING", logger="stt_app.benchmark_process"):
        benchmark_process._terminate_process_tree(process)

    assert process.poll() is None
    assert "benchmark_worker_survived_termination" in caplog.text
    assert "pid=1234" in caplog.text
