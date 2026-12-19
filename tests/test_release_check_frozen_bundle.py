from __future__ import annotations

import ctypes
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load_script():
    sys.path.insert(0, str(_SCRIPTS))
    spec = importlib.util.spec_from_file_location(
        "release_check_frozen_bundle", _SCRIPTS / "release_check_frozen_bundle.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["release_check_frozen_bundle"] = module
    spec.loader.exec_module(module)
    return module


script = _load_script()


@pytest.mark.parametrize("arch", ["win-arm64", "win-amd64"])
def test_installer_probes_require_the_matching_disposable_runner(monkeypatch, arch):
    import check_windows_arm64_bundle as bundle

    monkeypatch.setattr(bundle.sysconfig, "get_platform", lambda: arch)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    with pytest.raises(bundle.common.MissingPrerequisite):
        bundle.require_manual_runner(arch)
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    bundle.require_manual_runner(arch)
    with pytest.raises(bundle.common.MissingPrerequisite):
        bundle.require_manual_runner("another architecture")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    with pytest.raises(bundle.common.MissingPrerequisite):
        bundle.require_manual_runner(arch)


def test_upgrade_uses_the_runner_roaming_folder_and_rejects_existing_profiles(
    tmp_path, monkeypatch
):
    import check_windows_upgrade as upgrade

    monkeypatch.setenv("APPDATA", str(tmp_path))
    env = {"APPDATA": str(tmp_path / "redirected")}
    profile = upgrade.prepare_profile(env)
    assert profile == tmp_path / upgrade.APP_NAME
    assert Path(env["APPDATA"]) == profile.parent
    assert profile.is_dir()
    existing = profile / "settings.json"
    existing.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        upgrade.prepare_profile(env)
    assert existing.read_bytes() == b"existing"


def test_wrong_upgrade_destination_reports_the_expected_file_and_setup_evidence(
    tmp_path,
):
    import check_windows_upgrade as upgrade

    old = tmp_path / "stt_app.exe"
    old.write_bytes(b"old")
    archive = tmp_path / "portable.zip"
    with upgrade.zipfile.ZipFile(archive, "w") as package:
        package.writestr(old.name, b"new")
    (tmp_path / "upgrade.log").write_text("different folder", encoding="utf-8")
    with pytest.raises(RuntimeError) as failure:
        upgrade.verify_executable(old, archive, tmp_path)
    assert str(old) in str(failure.value)
    assert "different folder" in str(failure.value)
    old.write_bytes(b"new")
    upgrade.verify_executable(old, archive, tmp_path)


def test_upgrade_verifies_both_installers_and_relies_on_the_previous_directory(
    tmp_path, monkeypatch
):
    import check_windows_upgrade as upgrade

    installer = tmp_path / "test.exe"
    installer.write_bytes(b"fixture")
    digest = hashlib.sha256(b"fixture").hexdigest()
    checksum = installer.with_suffix(".exe.sha256")
    checksum.write_text(digest, encoding="ascii")
    calls = []

    def install(command, **_kwargs):
        calls.append(command)
        destination = tmp_path / "installed"
        destination.mkdir(exist_ok=True)
        (destination / "stt_app.exe").touch()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(upgrade.common, "run_child", install)
    with pytest.raises(ValueError, match="SHA-256"):
        upgrade.install_bundle(installer, tmp_path, {}, pinned_digest="0" * 64)
    upgrade.install_bundle(installer, tmp_path, {}, pinned_digest=digest)
    upgrade.install_bundle(installer, tmp_path, {}, upgrade=True)
    installer.write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        upgrade.install_bundle(installer, tmp_path, {}, upgrade=True)
    assert len(calls) == 2
    assert f"/DIR={tmp_path / 'installed'}" in calls[0]
    assert not any(arg.startswith("/DIR=") for arg in calls[1])


def test_the_default_model_is_one_of_the_preferred_models():
    from stt_app.config import DEFAULT_MODEL_SIZE

    assert DEFAULT_MODEL_SIZE in script.PREFERRED


def test_every_preferred_model_is_still_offered():
    """A retired model is no longer listed by the scan, so the check would
    skip its runtime for good: `small` was the only CTranslate2 model here."""
    from stt_app.config import LOCAL_MODEL_RUNTIME, VALID_MODEL_SIZES

    assert set(script.PREFERRED) <= set(VALID_MODEL_SIZES)
    covered = [LOCAL_MODEL_RUNTIME[name] for name in script.PREFERRED]
    assert len(covered) == len(set(covered))
    assert set(covered) == set(LOCAL_MODEL_RUNTIME.values())


def test_plan_models_runs_the_cached_ones_and_names_the_missing_ones():
    models, missing = script.plan_models(["large-v3-turbo", "parakeet-tdt-0.6b-v3"])

    assert models == ["parakeet-tdt-0.6b-v3", "large-v3-turbo"]
    assert missing == [
        "nemotron-3.5-asr-streaming-0.6b-int4",
        "cohere-transcribe-03-2026",
        "granite-5.0-470m-turboctc-multi",
    ]


def test_plan_models_uses_installed_alternatives_for_each_runtime():
    from stt_app.config import FLUID_SPEECH_PRO_MODEL_SIZE

    cohere_nano = "cohere-transcribe-2.0-nano"
    models, missing = script.plan_models(
        [cohere_nano, FLUID_SPEECH_PRO_MODEL_SIZE, "large-v3"]
    )

    assert models == [FLUID_SPEECH_PRO_MODEL_SIZE, "large-v3", cohere_nano]
    assert missing == [
        "nemotron-3.5-asr-streaming-0.6b-int4",
        "granite-5.0-470m-turboctc-multi",
    ]


def test_plan_models_keeps_preferred_models_when_alternatives_are_cached():
    from stt_app.config import FLUID_SPEECH_PRO_MODEL_SIZE

    models, missing = script.plan_models(
        [
            "large-v3",
            "cohere-transcribe-2.0-nano",
            FLUID_SPEECH_PRO_MODEL_SIZE,
            *script.PREFERRED,
        ]
    )

    assert models == list(script.PREFERRED)
    assert missing == []


@pytest.mark.parametrize(
    ("payload", "expected_models", "valid"),
    [
        ({"cached_models": []}, [], True),
        ({"cached_models": ["large-v3"]}, ["large-v3"], True),
        ({"cached_models": [42, None]}, [], False),
        ({"cached_models": ["", "unknown"]}, [], False),
        ({}, [], False),
        ({"cached_models": "large-v3"}, [], False),
        (["large-v3"], [], False),
    ],
)
def test_frozen_scan_checks_worker_payload_shape(
    monkeypatch, tmp_path, payload, expected_models, valid
):
    def run_scan(command, **_kwargs):
        output_path = Path(command[command.index("--output") + 1])
        output_path.write_text(json.dumps(payload), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(script.common, "run_child", run_scan)
    monkeypatch.setattr(script.common.Checks, "current", None)
    checks = script.common.Checks("test")

    assert (
        script.scan_pass(checks, tmp_path / "stt_app.exe", tmp_path) == expected_models
    )
    verdicts = {item["name"]: item["ok"] for item in checks.items}
    assert verdicts["frozen.scan.lists_the_cached_models"] is valid


def test_a_missing_default_model_is_reported_and_not_silently_dropped(
    monkeypatch, tmp_path, capsys
):
    """The owner's Hugging Face cache lacks the multilingual TurboCTC, so the
    check ran without covering the default model and said nothing."""
    exe = tmp_path / "stt_app.exe"
    exe.write_bytes(b"")
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF")
    report = tmp_path / "report.json"
    ran: list[list[str]] = []
    monkeypatch.setattr(script, "scan_pass", lambda *_a, **_k: ["large-v3-turbo"])
    monkeypatch.setattr(
        script,
        "run_benchmark_pass",
        lambda _checks, _name, _exe, _sandbox, options: ran.append(
            options["model_names"]
        ),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "release_check_frozen_bundle.py",
            "--exe",
            str(exe),
            "--clip",
            str(clip),
            "--no-gui",
            "--report",
            str(report),
        ],
    )

    script.main()

    out = capsys.readouterr().out
    assert ran == [["large-v3-turbo"]]
    assert "granite-5.0-470m-turboctc-multi is not on this PC" in out
    skipped = [
        item["name"]
        for item in json.loads(report.read_text(encoding="utf-8"))["checks"]
        if item["ok"] is None
    ]
    assert "frozen.benchmark.granite-5.0-470m-turboctc-multi" in skipped
    assert "frozen.benchmark.large-v3-turbo" not in skipped


def test_uncached_node_models_are_reported_for_each_device(monkeypatch, tmp_path):
    model = "cohere-transcribe-2.0-nano"
    exe = tmp_path / "stt_app.exe"
    exe.touch()
    clip = tmp_path / "clip.wav"
    clip.touch()
    report = tmp_path / "report.json"
    measured = []

    def run_pass(checks, name, _exe, _sandbox, options):
        measured.append((name, options["model_names"], options.get("webgpu_devices")))
        checks.passed("synthetic measurement")

    monkeypatch.setattr(script.common, "make_sandbox", lambda _prefix: tmp_path)
    monkeypatch.setattr(script, "scan_pass", lambda *_a, **_kw: [model])
    monkeypatch.setattr(script, "run_benchmark_pass", run_pass)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "release_check_frozen_bundle.py",
            "--exe",
            str(exe),
            "--clip",
            str(clip),
            "--no-gui",
            "--node-models",
            "--report",
            str(report),
        ],
    )

    assert script.main() == 0

    assert measured == [
        ("benchmark", [model], None),
        ("node", [model], ["webgpu", "cpu"]),
    ]
    skipped = {
        item["name"]
        for item in json.loads(report.read_text(encoding="utf-8"))["checks"]
        if item["ok"] is None and item["name"].startswith("frozen.node.")
    }
    assert skipped == {
        f"frozen.node.{name}.{device}"
        for name in script.NODE_MODELS
        if name != model
        for device in script.NODE_DEVICES
    }


@pytest.mark.parametrize(
    ("webgpu_device", "done", "expected"),
    [("webgpu", True, 0), (None, True, 1), ("cpu", True, 1), ("webgpu", False, 1)],
)
def test_frozen_node_check_requires_both_actual_devices_and_completion(
    monkeypatch, tmp_path, webgpu_device, done, expected
):
    model = "cohere-transcribe-2.0-nano"

    def case(requested_device, actual_device):
        return {
            "event": "case",
            "case": {
                "model": model,
                "requested_device": requested_device,
                "device": actual_device,
                "runs": [{"transcript": "Synthetic result"}],
            },
        }

    events = [case("cpu", "cpu")]
    if webgpu_device:
        events.append(case("webgpu", webgpu_device))
    if done:
        events.append({"event": "done"})
    stdout = "\n".join(script.EVENT_PREFIX + json.dumps(event) for event in events)
    monkeypatch.setattr(
        script.common,
        "run_child",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout=stdout, stderr=""),
    )
    monkeypatch.setattr(script.common.Checks, "current", None)
    checks = script.common.Checks("test")

    report = script.run_benchmark_pass(
        checks, "node", tmp_path / "stt_app.exe", tmp_path, {"model_names": [model]}
    )

    verdicts = {item["name"]: item["ok"] for item in checks.items}
    assert verdicts["frozen.node.worker_exits_cleanly"] is done
    assert verdicts["frozen.node.every_requested_device_was_measured"] is (
        webgpu_device == "webgpu"
    )
    assert report["cases"][0]["requested_device"] == "cpu"
    assert checks.finish() == expected


def test_gui_smoke_pass_disables_the_apps_startup_update_timer(monkeypatch, tmp_path):
    if sys.platform != "win32":
        # Importing the tray definition creates its callback type on Windows.
        # This test schedules a Qt timer without creating a native tray icon.
        monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    from stt_app import main as app

    monkeypatch.delenv("STT_APP_SKIP_STARTUP_UPDATE_CHECK", raising=False)
    launch_envs = []
    scheduled = []
    monkeypatch.setattr(
        app.QtCore.QTimer, "singleShot", lambda *args: scheduled.append(args)
    )

    def launch(_argv, *, env):
        launch_envs.append(env)
        return SimpleNamespace(poll=lambda: 0)

    monkeypatch.setattr(script.subprocess, "Popen", launch)
    monkeypatch.setattr(script.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(script.common.Checks, "current", None)

    script.gui_pass(script.common.Checks("test"), tmp_path / "stt_app.exe", tmp_path)

    monkeypatch.setenv(
        "STT_APP_SKIP_STARTUP_UPDATE_CHECK",
        launch_envs[0].get("STT_APP_SKIP_STARTUP_UPDATE_CHECK", ""),
    )
    app._schedule_startup_update_check(SimpleNamespace())
    assert scheduled == []

    monkeypatch.delenv("STT_APP_SKIP_STARTUP_UPDATE_CHECK")
    app._schedule_startup_update_check(SimpleNamespace())
    assert len(scheduled) == 1
