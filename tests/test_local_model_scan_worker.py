import json
from pathlib import Path

import pytest

import stt_app.local_model_scan_worker as worker
from stt_app.transcriber import local_faster_whisper, local_webgpu_asr


def test_scan_cached_models_delegates_to_inventory(monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(
        worker,
        "find_cached_models",
        lambda model_dir, *, strict: calls.append(model_dir) or ["small"],
    )

    assert worker.scan_cached_models(" /tmp/models ") == ["small"]
    assert calls == ["/tmp/models"]


def test_worker_main_writes_json_to_stdout(monkeypatch, capsys):
    monkeypatch.setattr(
        worker, "scan_cached_models", lambda _model_dir="": ["large-v3-turbo"]
    )

    assert worker.main(["--model-dir", "/tmp/models"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload == {"cached_models": ["large-v3-turbo"]}


def test_worker_main_writes_json_to_output_file(monkeypatch, tmp_path):
    monkeypatch.setattr(
        worker, "scan_cached_models", lambda _model_dir="": ["large-v3-turbo"]
    )
    output_path = tmp_path / "scan.json"

    assert (
        worker.main(["--model-dir", "/tmp/models", "--output", str(output_path)]) == 0
    )

    assert json.loads(output_path.read_text(encoding="utf-8")) == {
        "cached_models": ["large-v3-turbo"]
    }


def test_scan_failure_is_not_an_empty_inventory(tmp_path, monkeypatch):
    def fail(_model_dir):
        raise OSError("inventory unavailable")

    monkeypatch.setattr(local_webgpu_asr, "find_cached_webgpu_models", fail)
    output = tmp_path / "scan.json"
    assert worker.main(["--model-dir", str(tmp_path), "--output", str(output)]) != 0
    assert not output.exists()


def _write_complete_whisper_snapshot(snapshot: Path) -> None:
    snapshot.mkdir(parents=True)
    for name in (
        "config.json",
        "model.bin",
        "preprocessor_config.json",
        "tokenizer.json",
        "vocabulary.json",
    ):
        (snapshot / name).touch()


@pytest.mark.parametrize("blocked", ["snapshots", "snapshot", "model_file"])
def test_worker_reports_whisper_cache_access_failure(
    tmp_path, monkeypatch, capsys, blocked
):
    model_dir = str(tmp_path)
    cache = local_faster_whisper.download_destination_dir("large-v3", model_dir)
    assert cache is not None
    snapshots = cache / "snapshots"
    snapshot = snapshots / "legacy"
    _write_complete_whisper_snapshot(snapshot)

    # Inject errors at the filesystem boundary. chmod and ACLs are unreliable
    # across Windows, POSIX and elevated test accounts.
    real_iterdir = Path.iterdir
    real_stat = Path.stat
    blocked_path = {
        "snapshots": snapshots,
        "snapshot": snapshot,
        "model_file": snapshot / "model.bin",
    }[blocked]

    def iterdir(path):
        if blocked != "model_file" and path == blocked_path:
            raise PermissionError(f"cannot list {path}")
        return real_iterdir(path)

    def stat(path, *args, **kwargs):
        if blocked == "model_file" and path == blocked_path:
            raise PermissionError(f"cannot stat {path}")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(local_webgpu_asr, "find_cached_webgpu_models", lambda _dir: [])

    output = tmp_path / "scan.json"
    assert worker.main(["--model-dir", model_dir, "--output", str(output)]) == 1
    assert capsys.readouterr().err == "Local model scan failed: PermissionError\n"
    assert not output.exists()
    assert local_faster_whisper.find_cached_models(model_dir) == []


def test_worker_accepts_legacy_whisper_snapshot_after_broken_ref(tmp_path, monkeypatch):
    model_dir = str(tmp_path)
    cache = local_faster_whisper.download_destination_dir("large-v3", model_dir)
    assert cache is not None
    ref = cache / "refs" / "main"
    ref.parent.mkdir(parents=True)
    ref.write_bytes(b"\xff")
    snapshots = cache / "snapshots"
    incomplete = snapshots / "a-incomplete"
    incomplete.mkdir(parents=True)
    (incomplete / "config.json").touch()
    broken_blob = incomplete / "model.bin"
    broken_blob.touch()
    (snapshots / "b-not-a-directory").touch()
    _write_complete_whisper_snapshot(snapshots / "c-complete")

    real_stat = Path.stat

    def stat(path, *args, **kwargs):
        if path == broken_blob:
            # Listing a dangling link still finds its name.
            raise FileNotFoundError(f"missing link target for {path}")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(local_faster_whisper, "default_hf_cache_dir", lambda: model_dir)
    monkeypatch.setattr(local_webgpu_asr, "find_cached_webgpu_models", lambda _dir: [])

    assert worker.scan_cached_models(model_dir) == ["large-v3"]


def test_snapshot_scan_ignores_an_unreadable_optional_file(tmp_path, monkeypatch):
    folder = str(tmp_path)
    cache = local_faster_whisper.download_destination_dir("large-v3", folder)
    snapshot = cache / "snapshots" / "legacy"
    _write_complete_whisper_snapshot(snapshot)
    optional = snapshot / "README.md"
    optional.touch()
    original = Path.stat

    def stat(path, **kwargs):
        if path == optional:
            raise PermissionError("irrelevant file")
        return original(path, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert "large-v3" in worker.scan_cached_models(folder)
