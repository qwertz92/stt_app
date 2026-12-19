from __future__ import annotations

import importlib.util
import json
import logging
import subprocess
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


_LIST_KEY = "gsk-release-check-key-987"


class _KeyStore:
    def get_api_key(self, engine):
        return _LIST_KEY if engine == "groq" else None


@pytest.mark.parametrize(
    ("listed", "ok"),
    [
        (("whisper-large-v3-turbo", "whisper-large-v4"), True),
        # The default missing means the app's filter or the vendor changed.
        (("whisper-large-v4",), False),
        ((), False),
    ],
)
def test_a_model_list_passes_when_it_holds_the_default_model(
    script, monkeypatch, listed, ok
):
    calls = []

    def fake_list(engine, api_key, *, region=""):
        calls.append((engine, api_key, region))
        return listed

    monkeypatch.setattr(script, "list_engine_models", fake_list)
    checks = script.common.Checks("test")

    case = script.listing_case(checks, "groq", _KeyStore(), {})

    assert calls == [("groq", _LIST_KEY, "")]
    assert case["ok"] is ok
    assert checks.items[0]["ok"] is ok
    if "whisper-large-v4" in listed:
        assert "offered_untested=whisper-large-v4" in checks.items[0]["detail"]
    assert _LIST_KEY not in repr(case) + repr(checks.items)


def test_a_failed_model_list_is_a_failure_without_the_key(script, monkeypatch):
    def fake_list(engine, api_key, *, region=""):
        raise TranscriptionError("Groq model list: the API key was refused (HTTP 401).")

    monkeypatch.setattr(script, "list_engine_models", fake_list)
    checks = script.common.Checks("test")

    case = script.listing_case(checks, "groq", _KeyStore(), {})

    assert case["ok"] is False
    assert "refused (HTTP 401)" in checks.items[0]["detail"]
    assert _LIST_KEY not in repr(case) + repr(checks.items)


def test_soniox_lists_from_the_saved_region(script, monkeypatch):
    calls = []
    monkeypatch.setattr(
        script,
        "list_engine_models",
        lambda engine, api_key, *, region="": calls.append(region) or ("stt-async-v6",),
    )
    checks = script.common.Checks("test")

    script.listing_case(checks, "soniox", _KeyStore(), {"soniox_region": "eu"})

    assert calls == ["eu"]


def test_damaged_settings_stop_the_check_before_reading_keys(
    script, monkeypatch, tmp_path, capsys
):
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    profile = tmp_path / "stt_app"
    profile.mkdir()
    (profile / "settings.json").write_text("{damaged", encoding="utf-8")
    (profile / "settings.json.bak").write_text("{}", encoding="utf-8")
    report = tmp_path / "release-report.json"
    report.write_text('{"counts": {"ok": 1, "fail": 0, "skip": 0}}', encoding="ascii")
    monkeypatch.setattr(script, "REAL_APPDATA", tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["release_check_providers.py", "--clip", str(clip), "--report", str(report)],
    )
    monkeypatch.setattr(
        script, "KeyringSecretStore", lambda **_: pytest.fail("keys were accessed")
    )

    with pytest.raises(SystemExit) as exc:
        script.common.run_main(script.main)

    assert exc.value.code == 2
    payload = json.loads(report.read_text(encoding="ascii"))
    assert payload["counts"] == {"ok": 0, "fail": 0, "skip": 1}
    assert payload["checks"][0]["ok"] is None
    assert "Cannot verify the saved provider routes" in payload["checks"][0]["detail"]
    assert "NOTHING MEASURED" in capsys.readouterr().out


@pytest.mark.parametrize("writable", [True, False])
def test_missing_clip_updates_the_report_or_reports_a_write_failure(
    script, monkeypatch, tmp_path, capsys, writable
):
    report = tmp_path / "report.json" if writable else tmp_path
    if writable:
        report.write_text("stale", encoding="ascii")
    monkeypatch.setattr(
        sys,
        "argv",
        ["check", "--clip", str(tmp_path / "gone.wav"), "--report", str(report)],
    )
    with pytest.raises(SystemExit) as exc:
        script.common.run_main(script.main)
    output = capsys.readouterr().out
    assert "no such clip" in output
    assert "PASSED" not in output
    if writable:
        assert exc.value.code == 2
        assert json.loads(report.read_text(encoding="ascii"))["counts"]["skip"] == 1
    else:
        assert exc.value.code == 1
        assert "report not updated" in output


def _make_profile_redirect(redirect: Path, target: Path) -> None:
    if sys.platform == "win32":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(redirect), str(target)],
            capture_output=True,
            timeout=10,
        )
        if result.returncode or not redirect.is_junction():
            pytest.skip("mklink /J is not available here")
    else:
        redirect.symlink_to(target, target_is_directory=True)


def test_an_unavailable_profile_redirect_stops_the_check_before_reading_keys(
    script, monkeypatch, tmp_path
):
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    target = tmp_path / "profile-volume"
    profile = target / "Roaming" / "stt_app"
    profile.mkdir(parents=True)
    (profile / "settings.json").write_text('{"deepgram_region":"eu"}', encoding="utf-8")
    redirect = tmp_path / "RedirectedAppData"
    _make_profile_redirect(redirect, target)
    appdata = redirect / "Roaming"
    assert script.plan.real_settings_fields(appdata) == {"deepgram_region": "eu"}
    target.rename(tmp_path / "unavailable-profile-volume")

    monkeypatch.setattr(script, "REAL_APPDATA", appdata)
    monkeypatch.setattr(
        sys,
        "argv",
        ["release_check_providers.py", "--engine", "deepgram", "--clip", str(clip)],
    )
    monkeypatch.setattr(
        script, "KeyringSecretStore", lambda **_: pytest.fail("keys were accessed")
    )

    with pytest.raises(script.common.MissingPrerequisite, match="provider routes"):
        script.main()


@pytest.mark.parametrize("was_legacy", [True, False])
def test_profile_change_stops_the_check_before_reading_keys(
    script, monkeypatch, tmp_path, was_legacy
):
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    legacy = tmp_path / "tts_app"
    current = tmp_path / "stt_app"
    if was_legacy:
        legacy.mkdir()
        (legacy / "settings.json").write_text(
            '{"soniox_region":"eu"}', encoding="utf-8"
        )
    existing_appdata_root = script.plan.existing_appdata_root

    def concurrent_startup(**kwargs):
        profile = existing_appdata_root(**kwargs)
        if not current.exists():
            if was_legacy:
                legacy.rename(current)
            else:
                current.mkdir()
                (current / "settings.json").write_text(
                    '{"soniox_region":"eu"}', encoding="utf-8"
                )
        return profile

    monkeypatch.setattr(script.plan, "existing_appdata_root", concurrent_startup)
    monkeypatch.setattr(script, "REAL_APPDATA", tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["release_check_providers.py", "--engine", "soniox", "--clip", str(clip)],
    )
    monkeypatch.setattr(
        script, "KeyringSecretStore", lambda **_: pytest.fail("keys were accessed")
    )

    with pytest.raises(script.common.MissingPrerequisite, match="provider routes"):
        script.main()

    assert (current / "settings.json").read_text(encoding="utf-8") == (
        '{"soniox_region":"eu"}'
    )


@pytest.mark.parametrize("redirected", [False, True], ids=["same-path", "retarget"])
def test_readable_profile_replacement_stops_the_check_before_reading_keys(
    script, monkeypatch, tmp_path, redirected
):
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    original = tmp_path / "original"
    replacement = tmp_path / "replacement"
    for directory, region in ((original, "global"), (replacement, "eu")):
        profile = directory / "stt_app"
        profile.mkdir(parents=True)
        (profile / "settings.json").write_text(
            f'{{"deepgram_region":"{region}"}}', encoding="utf-8"
        )
    appdata = original
    if redirected:
        appdata = tmp_path / "redirect"
        _make_profile_redirect(appdata, original)

    load = script.plan.load_json_with_backup
    replaced = False

    def replace_profile_after_read(path, **kwargs):
        nonlocal replaced
        snapshot = load(path, **kwargs)
        assert snapshot == ({"deepgram_region": "global"}, "primary")
        if redirected:
            if sys.platform == "win32":
                appdata.rmdir()
            else:
                appdata.unlink()
            _make_profile_redirect(appdata, replacement)
        else:
            original.rename(tmp_path / "old-profile")
            replacement.rename(original)
        replaced = True
        return snapshot

    monkeypatch.setattr(
        script.plan, "load_json_with_backup", replace_profile_after_read
    )
    monkeypatch.setattr(script, "REAL_APPDATA", appdata)
    monkeypatch.setattr(
        sys,
        "argv",
        ["release_check_providers.py", "--engine", "deepgram", "--clip", str(clip)],
    )
    monkeypatch.setattr(
        script, "KeyringSecretStore", lambda **_: pytest.fail("keys were accessed")
    )

    with pytest.raises(script.common.MissingPrerequisite, match="provider routes"):
        script.main()

    assert replaced
    assert (appdata / "stt_app" / "settings.json").read_text(encoding="utf-8") == (
        '{"deepgram_region":"eu"}'
    )


def test_the_provider_check_uses_the_recovered_region(script, monkeypatch, tmp_path):
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    profile = tmp_path / "stt_app"
    profile.mkdir()
    (profile / "settings.json.bak").write_text(
        '{"soniox_region":"eu"}', encoding="utf-8"
    )
    monkeypatch.setattr(script, "REAL_APPDATA", tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["release_check_providers.py", "--engine", "soniox", "--clip", str(clip)],
    )
    monkeypatch.setattr(
        script,
        "KeyringSecretStore",
        lambda **_: SimpleNamespace(has_api_key=lambda engine: engine == "soniox"),
    )
    calls = []

    def fake_case(checks, engine, *args):
        settings = script.settings_for(engine, "de", args[-1])
        calls.append(settings.soniox_region)
        checks.passed(engine)
        return {}

    for name in ("batch_case", "streaming_case", "listing_case"):
        monkeypatch.setattr(script, name, fake_case)

    assert script.main() == 0
    assert calls == ["eu", "eu", "eu"]
    assert not (profile / "settings.json").exists()


@pytest.mark.parametrize("has_key", [True, False])
def test_the_model_list_check_runs_once_per_engine_with_a_key(
    script, monkeypatch, tmp_path, capsys, has_key
):
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    argv = ["release_check_providers.py", "--engine", "groq", "--clip", str(clip)]
    argv += ["--clip", str(clip), "--no-streaming", "--no-shutdown-probe"]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(script.plan, "real_settings_fields", lambda *_args: {})
    monkeypatch.setattr(
        script,
        "KeyringSecretStore",
        lambda **_kw: SimpleNamespace(has_api_key=lambda _engine: has_key),
    )
    ran = []

    def fake_case(kind):
        def run(checks, *_args):
            ran.append(kind)
            checks.passed(kind)
            return {}

        return run

    monkeypatch.setattr(script, "batch_case", fake_case("batch"))
    monkeypatch.setattr(script, "listing_case", fake_case("list"))

    script.main()

    out = capsys.readouterr().out
    if has_key:
        assert ran == ["batch", "batch", "list"]
    else:
        assert ran == []
        assert "SKIP groq.model_list: no groq key" in out
    assert "SKIP openai.model_list: not selected with --engine" in out
