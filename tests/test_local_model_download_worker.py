import io
import json
import threading
from types import SimpleNamespace

import stt_app.local_model_download_worker as worker
from stt_app.local_model_download import model_download_process_error
from stt_app.model_download_progress import (
    DOWNLOAD_EVENT_PREFIX,
    DOWNLOAD_PROGRESS_UNKNOWN,
)


def _events(captured: str) -> list[dict]:
    return [
        json.loads(line[len(DOWNLOAD_EVENT_PREFIX) :])
        for line in captured.splitlines()
        if line.startswith(DOWNLOAD_EVENT_PREFIX)
    ]


def test_download_worker_initializes_trust_and_downloads(monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(
        worker,
        "inject_system_trust_store",
        lambda: calls.append("trust"),
    )
    monkeypatch.setattr(
        worker,
        "sync_ca_bundle_env_vars",
        lambda: calls.append("env"),
    )
    monkeypatch.setattr(
        worker,
        "download_model_snapshot",
        lambda model, model_dir, progress_hook=None, mirror_hook=None: calls.append(
            (model, model_dir, callable(progress_hook), callable(mirror_hook))
        ),
    )

    result = worker.main(["--model", "small", "--model-dir", "/tmp/models"])

    assert result == 0
    assert calls == ["trust", "env", ("small", "/tmp/models", True, True)]


def test_download_worker_streams_the_downloaders_byte_counts(monkeypatch, capsys):
    """The parent shows these numbers instead of sizing the destination.

    Directory growth is only a faithful proxy while the downloader writes
    sequentially, and the Xet-backed repos do not.
    """
    monkeypatch.setattr(worker, "inject_system_trust_store", lambda: None)
    monkeypatch.setattr(worker, "sync_ca_bundle_env_vars", lambda: None)

    def fake_download(_model, _model_dir, progress_hook=None, mirror_hook=None):
        progress_hook(0, 552_442_697, 0)
        progress_hook(100_000_000, 552_442_697, 100_000_000)
        progress_hook(552_442_697, 552_442_697, 505_288_753)

    monkeypatch.setattr(worker, "download_model_snapshot", fake_download)
    monkeypatch.setattr(worker, "_MIN_EVENT_INTERVAL_S", 0.0)

    assert worker.main(["--model", "granite-5.0-470m-turboctc-multi"]) == 0

    events = _events(capsys.readouterr().out)
    assert events[-1] == {
        "event": "bytes",
        "done": 552_442_697,
        "total": 552_442_697,
        "transferred": 505_288_753,
    }
    assert [event["done"] for event in events] == [0, 100_000_000, 552_442_697]


def test_the_reporter_throttles_but_publishes_a_changed_total_at_once(capsys):
    """hf_xet reports every 200 ms and http_get once per 10 MiB chunk, so the
    throttle costs nothing there -- but the total is what the percentage is
    measured against, and it settles in the first second."""
    reporter = worker.ProgressReporter(min_interval_s=1_000.0)

    reporter.report(1_000, 1_000, 1_000)
    reporter.report(2_000, 1_000, 2_000)  # throttled: same total, too soon
    reporter.report(3_000, 552_000_000, 3_000)  # the weight file's metadata landed

    events = _events(capsys.readouterr().out)
    assert [(event["done"], event["total"]) for event in events] == [
        (1_000, 1_000),
        (3_000, 552_000_000),
    ]


def test_the_reporter_flushes_the_sample_the_throttle_held_back(capsys):
    reporter = worker.ProgressReporter(min_interval_s=1_000.0)
    reporter.report(1_000, 552_000_000, 1_000)
    reporter.report(552_000_000, 552_000_000, 552_000_000)
    capsys.readouterr()

    reporter.flush()

    events = _events(capsys.readouterr().out)
    assert [(event["done"], event["total"]) for event in events] == [
        (552_000_000, 552_000_000)
    ]


def test_a_sample_held_back_by_the_throttle_is_published_when_the_interval_ends(
    monkeypatch,
):
    """On plain HTTP hub updates the file bar and then the transfer bar for
    the same 10 MiB chunk. The first call is published, the second falls inside
    the throttle, and nothing else follows for a whole chunk (2.6 s at 4 MB/s):
    the network count would reach the parent one step late."""
    events: list[dict] = []
    both = threading.Event()

    def collect(event):
        events.append(event)
        if len(events) == 2:
            both.set()

    monkeypatch.setattr(worker, "_emit", collect)
    reporter = worker.ProgressReporter(min_interval_s=0.05)

    reporter.report(10_485_760, 553_001_889, 0)
    reporter.report(10_485_760, 553_001_889, 10_485_760)

    assert both.wait(timeout=5.0)
    assert [event["transferred"] for event in events] == [0, 10_485_760]


def test_the_reported_count_never_goes_backwards(capsys):
    reporter = worker.ProgressReporter(min_interval_s=0.0)
    reporter.report(100, 1_000, 100)
    reporter.report(50, 1_000, 50)

    events = _events(capsys.readouterr().out)
    assert [event["done"] for event in events] == [100]


def test_the_reporter_publishes_the_network_bytes_beside_the_file_bytes(capsys):
    """The rate is measured on what crossed the network; the percentage on
    the file. They differ by hf_xet's block-wise writes and deduplication."""
    reporter = worker.ProgressReporter(min_interval_s=0.0)

    reporter.report(2_500_000, 553_001_889, 40_000_000)
    reporter.report(2_500_000, 553_001_889, 41_400_000)
    reporter.report(553_001_889, 553_001_889, 505_288_753)

    events = _events(capsys.readouterr().out)
    assert [(e["done"], e["transferred"]) for e in events] == [
        (2_500_000, 40_000_000),
        (2_500_000, 41_400_000),
        (553_001_889, 505_288_753),
    ]


def test_the_network_count_never_goes_backwards_either(capsys):
    reporter = worker.ProgressReporter(min_interval_s=0.0)
    reporter.report(100, 1_000, 90)
    reporter.report(100, 1_000, 80)

    events = _events(capsys.readouterr().out)
    assert [event["transferred"] for event in events] == [90]


def test_the_unknown_sentinel_reaches_the_parent(capsys):
    """Sent when the download changes hands to the ModelScope mirror, which
    has no hook: the parent drops the sample rather than freezing the last
    figure on screen for the whole mirror transfer."""
    reporter = worker.ProgressReporter(min_interval_s=1_000.0)
    reporter.report(100, 1_000, 100)
    capsys.readouterr()

    reporter.report(
        DOWNLOAD_PROGRESS_UNKNOWN,
        DOWNLOAD_PROGRESS_UNKNOWN,
        DOWNLOAD_PROGRESS_UNKNOWN,
    )

    events = _events(capsys.readouterr().out)
    assert events == [
        {
            "event": "bytes",
            "done": DOWNLOAD_PROGRESS_UNKNOWN,
            "total": DOWNLOAD_PROGRESS_UNKNOWN,
        }
    ]


_UNKNOWN = {
    "event": "bytes",
    "done": DOWNLOAD_PROGRESS_UNKNOWN,
    "total": DOWNLOAD_PROGRESS_UNKNOWN,
}


def _retire(reporter):
    reporter.report(
        DOWNLOAD_PROGRESS_UNKNOWN, DOWNLOAD_PROGRESS_UNKNOWN, DOWNLOAD_PROGRESS_UNKNOWN
    )


def test_a_pending_publication_does_not_outlive_the_unknown_mark(monkeypatch):
    """Hugging Face gave up with a sample held back by the throttle; the timer
    that would publish it must not fire after the mark and bring the old
    percentage back while the mirror downloads."""
    events: list[dict] = []
    monkeypatch.setattr(worker, "_emit", events.append)
    reporter = worker.ProgressReporter(min_interval_s=0.2)
    reporter.report(110_000_000, 552_000_000, 110_000_000)
    reporter.report(111_000_000, 552_000_000, 111_000_000)  # held back, timer armed

    _retire(reporter)
    threading.Event().wait(0.5)  # longer than the interval the timer waits for

    assert events[-1] == _UNKNOWN
    assert [event["done"] for event in events] == [110_000_000, -1]


def test_a_sample_taken_before_the_unknown_mark_is_never_written_after_it(
    monkeypatch,
):
    """A hook thread that took its sample and is still writing it when the mark
    arrives: the mark waits, so the two stay in order."""
    events: list[dict] = []
    inside = threading.Event()
    gate = threading.Event()

    def slow_emit(event):
        if event["done"] != DOWNLOAD_PROGRESS_UNKNOWN:
            inside.set()
            assert gate.wait(timeout=5.0)
        events.append(event)

    monkeypatch.setattr(worker, "_emit", slow_emit)
    reporter = worker.ProgressReporter(min_interval_s=0.0)
    writer = threading.Thread(
        target=reporter.report, args=(110_000_000, 552_000_000, 110_000_000)
    )
    writer.start()
    assert inside.wait(timeout=5.0)
    marker = threading.Thread(target=_retire, args=(reporter,))
    marker.start()
    marker.join(timeout=0.3)  # the mark must not overtake the sample
    gate.set()
    writer.join(timeout=5.0)
    marker.join(timeout=5.0)

    assert [event["done"] for event in events] == [110_000_000, -1]


def test_the_final_flush_after_the_mirror_leaves_the_parent_on_unknown(
    monkeypatch,
):
    """`main` flushes when the download ends; after a mirror download that
    reported nothing it must not publish Hugging Face's last sample."""
    events: list[dict] = []
    monkeypatch.setattr(worker, "_emit", events.append)
    reporter = worker.ProgressReporter(min_interval_s=0.0)
    reporter.report(110_000_000, 552_000_000, 110_000_000)
    _retire(reporter)

    reporter.flush()

    assert events[-1] == _UNKNOWN
    assert [event["done"] for event in events] == [110_000_000, -1]


def test_a_late_report_from_the_failed_download_is_ignored(monkeypatch):
    events: list[dict] = []
    monkeypatch.setattr(worker, "_emit", events.append)
    reporter = worker.ProgressReporter(min_interval_s=0.0)
    _retire(reporter)

    reporter.report(1_000, 552_000_000, 1_000)

    assert events == [_UNKNOWN]


def test_a_failing_stdout_never_breaks_the_download(monkeypatch):
    """`report` runs inside huggingface_hub's and hf_xet's own callbacks, and
    the parent may have closed its read end of the pipe."""

    class _Broken:
        def write(self, _text):
            raise OSError("pipe closed")

        def flush(self):
            raise OSError("pipe closed")

    monkeypatch.setattr(worker.sys, "stdout", _Broken())

    worker.ProgressReporter(min_interval_s=0.0).report(1, 2, 1)


def test_download_worker_reports_failure(monkeypatch, capsys):
    monkeypatch.setattr(worker, "inject_system_trust_store", lambda: None)
    monkeypatch.setattr(worker, "sync_ca_bundle_env_vars", lambda: None)
    monkeypatch.setattr(
        worker,
        "download_model_snapshot",
        lambda _model, _model_dir, progress_hook=None, mirror_hook=None: (
            _ for _ in ()
        ).throw(RuntimeError("failed")),
    )

    result = worker.main(["--model", "small"])

    assert result == 1
    assert capsys.readouterr().err.strip() == f'{worker.DOWNLOAD_ERROR_PREFIX}"failed"'


def test_parent_reads_every_source_reason_without_stderr_noise(monkeypatch, capsys):
    reason = (
        "Hugging Face Hub metadata was unavailable.\n"
        "Check your internet connection. modelscope.cn: missing. "
        "modelscope.ai: timed out."
    )

    def fail(*args, **kwargs):
        worker.sys.stderr.write("Unrelated SDK warning")
        raise RuntimeError(reason)

    monkeypatch.setattr(worker, "download_model_snapshot", fail)
    monkeypatch.setattr(worker, "inject_system_trust_store", lambda: None)
    monkeypatch.setattr(worker, "sync_ca_bundle_env_vars", lambda: None)

    assert worker.main(["--model", "large-v3"]) == 1
    process = SimpleNamespace(
        wait=lambda **_kwargs: 1,
        _stt_error_log=io.StringIO(capsys.readouterr().err + "Late SDK warning\n"),
    )
    assert model_download_process_error(process) == " ".join(reason.splitlines())


def test_download_worker_names_the_modelscope_host(monkeypatch, capsys):
    """The parent shows which site served the files; the worker is the only
    process that knows."""
    monkeypatch.setattr(worker, "inject_system_trust_store", lambda: None)
    monkeypatch.setattr(worker, "sync_ca_bundle_env_vars", lambda: None)

    def fake_download(_model, _model_dir, progress_hook=None, mirror_hook=None):
        mirror_hook("modelscope.ai")

    monkeypatch.setattr(worker, "download_model_snapshot", fake_download)

    assert worker.main(["--model", "parakeet-tdt-0.6b-v3"]) == 0

    assert {"event": "mirror", "host": "modelscope.ai"} in _events(
        capsys.readouterr().out
    )
