from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from stt_app.transcriber._job_poll import poll_job
from stt_app.transcriber.base import TranscriptionError

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
_SHUTDOWN_CHECK = "assemblyai.quit_during_the_batch_poll"


@pytest.fixture
def script(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(_SCRIPTS))
    import _release_check_common as common

    monkeypatch.setattr(common, "make_sandbox", lambda _prefix: tmp_path)
    monkeypatch.setattr(common, "redirect_this_process_to", lambda _sandbox: None)
    monkeypatch.setattr(common.Checks, "current", None)
    # Import the real script without retaining its process-wide setup.
    monkeypatch.setattr(logging.getLogger(), "addHandler", lambda _handler: None)
    monkeypatch.setattr(logging.getLogger("stt_app"), "setLevel", lambda _level: None)
    spec = importlib.util.spec_from_file_location(
        "release_check_providers", _SCRIPTS / "release_check_providers.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PollingTranscriber:
    _client = object()

    @staticmethod
    def _fetch_transcript(_sdk, _transcript_id, client):
        assert client is PollingTranscriber._client
        return "processing"

    def transcribe_batch(self, _audio):
        return poll_job(
            lambda: self._fetch_transcript(None, "test-job", self._client),
            status_of=str,
            terminal={"completed"},
            provider="AssemblyAI",
            job_id="test-job",
            max_wait_s=5,
            interval_s=0.1,
        )


def test_shutdown_probe_fails_when_upload_fails_before_polling(
    script, monkeypatch, tmp_path
):
    class UploadFails(PollingTranscriber):
        def transcribe_batch(self, _audio):
            raise TranscriptionError("Upload failed: service unavailable")

    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    monkeypatch.setattr(script, "create_transcriber", lambda *_a, **_kw: UploadFails())
    checks = script.common.Checks("test")

    result = script.shutdown_case(checks, clip, None, {})

    assert result["ok"] is False
    assert checks.items[0]["ok"] is False
    assert "Upload failed" in checks.items[0]["detail"]


def test_shutdown_probe_passes_when_the_poll_reports_interruption(
    script, monkeypatch, tmp_path
):
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    monkeypatch.setattr(
        script, "create_transcriber", lambda *_a, **_kw: PollingTranscriber()
    )
    checks = script.common.Checks("test")

    result = script.shutdown_case(checks, clip, None, {})

    assert result["ok"] is True
    assert "job id test-job" in result["error"]
    assert checks.items[0]["ok"] is True


@pytest.mark.parametrize(
    ("fetch_error", "verdict"), [("AssemblyAI returned HTTP 401", False), (None, None)]
)
def test_shutdown_probe_distinguishes_a_failed_fetch_from_a_completed_job(
    script, monkeypatch, tmp_path, fetch_error, verdict
):
    class FinishingTranscriber(PollingTranscriber):
        @staticmethod
        def _fetch_transcript(_sdk, _transcript_id, _client):
            if fetch_error:
                raise TranscriptionError(fetch_error)
            return "completed"

    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    monkeypatch.setattr(
        script, "create_transcriber", lambda *_a, **_kw: FinishingTranscriber()
    )
    checks = script.common.Checks("test")

    result = script.shutdown_case(checks, clip, None, {})

    assert result["poll_started_before_quit"] is True
    assert result["ok"] is verdict
    assert checks.items[0]["ok"] is verdict


@pytest.mark.parametrize("skip_shutdown", [False, True])
def test_assemblyai_can_be_limited_to_one_batch_and_one_realtime(
    script, monkeypatch, tmp_path, skip_shutdown, capsys
):
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    argv = ["release_check_providers.py", "--engine", "assemblyai", "--clip", str(clip)]
    if skip_shutdown:
        argv.append("--no-shutdown-probe")
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(script.plan, "real_settings_fields", lambda *_args: {})
    read_engines = []

    def credentials(*, migrate_legacy_keys):
        assert not migrate_legacy_keys

        def has_api_key(engine):
            read_engines.append(engine)
            return True

        return SimpleNamespace(has_api_key=has_api_key)

    monkeypatch.setattr(script, "KeyringSecretStore", credentials)
    ran = []

    def fake_case(mode):
        def run(checks, *_args):
            ran.append(mode)
            checks.passed(mode)
            return {}

        return run

    monkeypatch.setattr(script, "batch_case", fake_case("batch"))
    monkeypatch.setattr(script, "streaming_case", fake_case("realtime"))
    monkeypatch.setattr(script, "shutdown_case", fake_case("shutdown"))

    assert script.main() == 0
    assert read_engines == ["assemblyai"]

    assert ran == (
        ["batch", "realtime"] if skip_shutdown else ["batch", "realtime", "shutdown"]
    )
    if skip_shutdown:
        assert (
            f"SKIP {_SHUTDOWN_CHECK}: --no-shutdown-probe was given"
            in capsys.readouterr().out
        )
