from __future__ import annotations

import hashlib
import io
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import time
import wave
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import pytest

from stt_app.config import (
    FLUID_SPEECH_PRO_MODEL_SIZE,
    GRANITE_CTC_MODEL_SIZE,
    LOCAL_NEMOTRON_MODEL_SIZES,
    LOCAL_ONNX_MODEL_PRECISION,
    LOCAL_ONNX_MODEL_SIZES,
    LOCAL_WEBGPU_MODEL_SIZES,
    MODEL_REPO_MAP,
    PARAKEET_MODEL_SIZE,
    PINNED_MODEL_FILES,
    PinnedFile,
    PinnedModelFiles,
)
from stt_app.transcriber import local_webgpu_asr
from stt_app.transcriber.base import TranscriptionCanceled, TranscriptionError
from stt_app.transcriber.local_webgpu_asr import (
    LocalOnnxWebGpuTranscriber,
    download_webgpu_model_snapshot,
    find_cached_webgpu_models,
    resolve_cached_webgpu_model_path,
)


def _materialise_required_files(
    repo_id: str,
    local_dir: str,
    allow_patterns: tuple[str, ...] | list[str] | None = None,
) -> None:
    """Give a faked download the files a real one would leave behind.

    ``download_webgpu_model_snapshot`` refuses to report success when the
    weights are absent, because a mirror can serve a repo's metadata without
    its large files and used to leave an unloadable model behind. A stub that
    writes nothing is that same case, so these tests would otherwise assert
    against a failure.

    Only files matching ``allow_patterns`` are written, because that is all a
    real ``snapshot_download`` would fetch. A required file no pattern selects
    is a genuine defect, and the fake has to be able to expose it rather than
    paper over it.
    """
    model_name = next(
        (name for name, repo in MODEL_REPO_MAP.items() if repo == repo_id),
        "",
    )
    required = local_webgpu_asr._REQUIRED_FILES.get(model_name)
    if not required:
        return
    root = Path(local_dir)
    for relative in required if allow_patterns is None else allow_patterns:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")


def _write_required_snapshot(base: Path, model_name: str, snapshot_id: str = "abc123"):
    repo_id = local_webgpu_asr._repo_id_for_model(model_name)
    assert repo_id is not None
    snapshot = (
        base / f"models--{repo_id.replace('/', '--')}" / "snapshots" / snapshot_id
    )
    for relative in local_webgpu_asr._REQUIRED_FILES[model_name]:
        path = snapshot / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    return snapshot


class _FakeProcess:
    def __init__(self):
        self.stdin = io.StringIO()
        self.stdout = None
        self.stderr = None
        self.wait_calls = 0
        self.terminated = False
        self.killed = False
        self.returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.wait_calls += 1
        self.returncode = 0
        return 0

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


def test_find_cached_webgpu_models_detects_complete_q4_snapshots(tmp_path):
    snapshot = _write_required_snapshot(tmp_path, "cohere-transcribe-03-2026")

    assert (
        resolve_cached_webgpu_model_path(
            "cohere-transcribe-03-2026",
            str(tmp_path),
        )
        == snapshot
    )
    assert find_cached_webgpu_models(str(tmp_path)) == ["cohere-transcribe-03-2026"]


def test_selectable_webgpu_models_keep_both_cohere_generations_and_granite():
    """Granite 4.0 and 4.1 were retired on 2026-11-25 for 5.0; every
    selectable ONNX model runs through the one Transformers.js pipeline."""
    assert LOCAL_WEBGPU_MODEL_SIZES == (
        "cohere-transcribe-03-2026",
        "cohere-transcribe-2.0-nano",
        "cohere-transcribe-2.0",
        "granite-speech-5.0-2b",
    )
    assert LOCAL_ONNX_MODEL_PRECISION["granite-speech-5.0-2b"] == "q4"
    assert MODEL_REPO_MAP["granite-speech-5.0-2b"] == (
        "ibm-granite/granite-speech-5.0-2b-ONNX"
    )


@pytest.mark.parametrize(
    ("model", "language", "expected"),
    [
        ("cohere-transcribe-2.0-nano", "auto", {}),
        ("cohere-transcribe-2.0", "en", {"language": "en"}),
    ],
)
def test_cohere_v2_request_keeps_the_exports_generation_and_language_defaults(
    monkeypatch, model, language, expected
):
    transcriber = LocalOnnxWebGpuTranscriber(
        model, language_mode=language, device="cpu"
    )
    process = _FakeProcess()
    state = local_webgpu_asr._NodeProcessState(process, queue.Queue(), deque())
    monkeypatch.setattr(transcriber, "_process_state", state)
    monkeypatch.setattr(transcriber, "_ensure_process", lambda: None)
    monkeypatch.setattr(
        transcriber,
        "_read_json_message",
        lambda *args: {"id": 1, "ok": True, "text": "Test.", "device": "cpu"},
    )

    assert transcriber.transcribe_batch(b"sample") == "Test."
    request = json.loads(process.stdin.getvalue())
    assert {
        key: value
        for key, value in request.items()
        if key in {"language", "maxNewTokens"}
    } == expected


def test_cohere_v2_rejects_an_unsupported_language_before_loading():
    with pytest.raises(ValueError, match="does not support the language 'ru'"):
        LocalOnnxWebGpuTranscriber("cohere-transcribe-2.0-nano", language_mode="ru")


def test_cohere_v2_2b_inventory_requires_both_encoder_shards(tmp_path):
    model = "cohere-transcribe-2.0"
    snapshot = _write_required_snapshot(tmp_path, model)

    assert resolve_cached_webgpu_model_path(model, str(tmp_path)) == snapshot
    (snapshot / "onnx/encoder_model_q4.onnx_data_1").unlink()
    assert resolve_cached_webgpu_model_path(model, str(tmp_path)) is None


def test_selectable_local_onnx_models_include_nemotron_int4():
    model_name = "nemotron-3.5-asr-streaming-0.6b-int4"

    assert model_name in LOCAL_NEMOTRON_MODEL_SIZES
    assert model_name in LOCAL_ONNX_MODEL_SIZES
    assert model_name in MODEL_REPO_MAP
    assert LOCAL_ONNX_MODEL_PRECISION[model_name] == "int4"


def test_nemotron_snapshot_is_discovered_by_shared_onnx_inventory(tmp_path):
    model_name = "nemotron-3.5-asr-streaming-0.6b-int4"
    snapshot = _write_required_snapshot(tmp_path, model_name)

    assert resolve_cached_webgpu_model_path(model_name, str(tmp_path)) == snapshot
    assert find_cached_webgpu_models(str(tmp_path)) == [model_name]


def _pin_fake_hub_files(monkeypatch):
    digest = hashlib.sha256(b"x").hexdigest()
    for name in LOCAL_ONNX_MODEL_SIZES:
        pin = PINNED_MODEL_FILES[name]
        monkeypatch.setitem(
            PINNED_MODEL_FILES,
            name,
            PinnedModelFiles(
                pin.revision, {path: PinnedFile(1, digest) for path in pin.files}
            ),
        )


def test_download_nemotron_snapshot_uses_root_int4_graph_patterns(
    monkeypatch,
    tmp_path,
):
    _pin_fake_hub_files(monkeypatch)
    calls = []

    def fake_snapshot_download(repo_id, **kwargs):
        calls.append((repo_id, kwargs))
        _materialise_required_files(
            repo_id, kwargs["local_dir"], kwargs.get("allow_patterns")
        )
        return str(tmp_path / "snapshot")

    monkeypatch.setitem(
        sys.modules,
        "huggingface_hub",
        SimpleNamespace(snapshot_download=fake_snapshot_download),
    )

    download_webgpu_model_snapshot(
        "nemotron-3.5-asr-streaming-0.6b-int4",
        str(tmp_path),
    )

    _repo_id, kwargs = calls[0]
    assert {"encoder.onnx", "encoder.onnx.data", "genai_config.json"} <= set(
        kwargs["allow_patterns"]
    )


def test_download_webgpu_model_snapshot_uses_q4_allow_patterns(monkeypatch, tmp_path):
    _pin_fake_hub_files(monkeypatch)
    calls = []

    def fake_snapshot_download(repo_id, **kwargs):
        calls.append((repo_id, kwargs))
        _materialise_required_files(
            repo_id, kwargs["local_dir"], kwargs.get("allow_patterns")
        )
        return str(tmp_path / "snapshot")

    monkeypatch.setitem(
        sys.modules,
        "huggingface_hub",
        SimpleNamespace(snapshot_download=fake_snapshot_download),
    )

    result = download_webgpu_model_snapshot(
        "granite-speech-5.0-2b",
        str(tmp_path),
    )

    assert result == str(tmp_path / "granite-speech-5.0-2b-ONNX")
    repo_id, kwargs = calls[0]
    assert repo_id == MODEL_REPO_MAP["granite-speech-5.0-2b"]
    assert Path(result) in Path(kwargs["local_dir"]).parents
    assert kwargs["max_workers"] == 2
    assert "onnx/audio_encoder_q4.onnx_data" in kwargs["allow_patterns"]
    assert "onnx/decoder_model_merged_q4f16.onnx_data" in kwargs["allow_patterns"]
    assert "chat_template.jinja" in kwargs["allow_patterns"]
    # Only the q4 encoder and the q4f16 embedding and decoder graphs are
    # named; no wildcard may pull in other `onnx/` variants.
    assert not [p for p in kwargs["allow_patterns"] if p.startswith("onnx/*")]


@pytest.mark.parametrize("model_name", LOCAL_ONNX_MODEL_SIZES)
def test_download_destination_matches_the_local_dir_actually_downloaded_into(
    monkeypatch,
    tmp_path,
    model_name,
):
    """Download progress is derived from growth of the destination directory, so
    the advertised destination and the directory `snapshot_download` writes into
    must never drift apart."""
    _pin_fake_hub_files(monkeypatch)
    calls = []

    def fake_snapshot_download(repo_id, **kwargs):
        calls.append((repo_id, kwargs))
        _materialise_required_files(
            repo_id, kwargs["local_dir"], kwargs.get("allow_patterns")
        )
        return str(tmp_path / "snapshot")

    monkeypatch.setitem(
        sys.modules,
        "huggingface_hub",
        SimpleNamespace(snapshot_download=fake_snapshot_download),
    )

    download_webgpu_model_snapshot(model_name, str(tmp_path))

    _, kwargs = calls[0]
    destination = local_webgpu_asr.webgpu_download_destination(
        model_name, str(tmp_path)
    )
    assert destination is not None
    assert destination in Path(kwargs["local_dir"]).parents
    assert local_webgpu_asr._valid_snapshot_path(model_name, destination) == destination


def test_download_destination_is_unknown_for_an_unmapped_model():
    assert local_webgpu_asr.webgpu_download_destination("not-a-model") is None


def test_an_orphaned_partial_is_gone_before_the_onnx_download_starts(
    monkeypatch, tmp_path
):
    """huggingface_hub 1.32.0 downloads to a process-unique
    `<etag>.<8 hex>.incomplete` and never reads one back, so a partial left by
    a killed download is dead weight that only holds the reported percentage
    at the high-water mark it describes. In this layout hub keeps it under
    `<local_dir>/.cache/huggingface/download/`.
    """
    model_name = "granite-speech-5.0-2b"
    destination = tmp_path / "granite-speech-5.0-2b-ONNX"
    downloads = destination / ".cache" / "huggingface" / "download"
    downloads.mkdir(parents=True)
    orphan = downloads / "model_q4.onnx.1a2b3c4d.incomplete"
    orphan.write_bytes(b"x" * 1_000)
    seen: list[bool] = []
    _pin_fake_hub_files(monkeypatch)

    def fake_snapshot_download(repo_id, **kwargs):
        seen.append(orphan.exists())
        _materialise_required_files(
            repo_id, kwargs["local_dir"], kwargs.get("allow_patterns")
        )
        return str(tmp_path / "snapshot")

    monkeypatch.setitem(
        sys.modules,
        "huggingface_hub",
        SimpleNamespace(snapshot_download=fake_snapshot_download),
    )

    download_webgpu_model_snapshot(model_name, str(tmp_path))

    assert seen == [False]


def test_required_file_validation_accepts_granite_5_0_2b_q4_snapshot(tmp_path):
    snapshot = _write_required_snapshot(tmp_path, "granite-speech-5.0-2b")

    assert (
        resolve_cached_webgpu_model_path("granite-speech-5.0-2b", str(tmp_path))
        == snapshot
    )
    assert find_cached_webgpu_models(str(tmp_path)) == ["granite-speech-5.0-2b"]


def test_required_file_validation_rejects_incomplete_granite_5_0_snapshot(tmp_path):
    snapshot = _write_required_snapshot(tmp_path, "granite-speech-5.0-2b")
    (snapshot / "onnx/decoder_model_merged_q4f16.onnx_data").unlink()

    assert (
        resolve_cached_webgpu_model_path(
            "granite-speech-5.0-2b",
            str(tmp_path),
        )
        is None
    )


@pytest.mark.parametrize(
    "content",
    [b"", b"version https://git-lfs.github.com/spec/v1\noid sha256:0000\nsize 100\n"],
)
def test_corrupt_onnx_files_are_rejected_in_inventory(tmp_path, content):
    model = "granite-speech-5.0-2b"
    repo = MODEL_REPO_MAP[model]
    root = local_webgpu_asr.webgpu_download_destination(model, str(tmp_path))
    _materialise_required_files(repo, str(root))
    assert resolve_cached_webgpu_model_path(model, str(tmp_path)) == root

    bad_file = "onnx/decoder_model_merged_q4f16.onnx_data"
    (root / bad_file).write_bytes(content)
    assert resolve_cached_webgpu_model_path(model, str(tmp_path)) is None


def test_webgpu_transcriber_defaults_auto_language_to_german():
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026",
        language_mode="auto",
    )

    assert transcriber._language_arg() == "de"


def test_granite_webgpu_transcriber_allows_auto_language():
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="granite-speech-5.0-2b",
        language_mode="auto",
    )

    assert transcriber._language_arg() == ""


def test_granite_5_0_transcriber_allows_auto_and_french_language():
    auto_transcriber = LocalOnnxWebGpuTranscriber(
        model_size="granite-speech-5.0-2b",
        language_mode="auto",
    )
    french_transcriber = LocalOnnxWebGpuTranscriber(
        model_size="granite-speech-5.0-2b",
        language_mode="fr",
    )

    assert auto_transcriber._language_arg() == ""
    assert french_transcriber._language_arg() == "fr"


@pytest.mark.parametrize("model_name", LOCAL_ONNX_MODEL_SIZES)
def test_every_required_file_is_covered_by_the_download_allow_patterns(model_name):
    """A required file the download never fetches is unrecoverable at runtime:
    the snapshot check fails, an online retry re-downloads, the allow-pattern
    for a nonexistent file matches nothing, and the same check fails again.
    This is what made the (since retired) Granite 4.1 Plus permanently
    unusable."""
    layout = local_webgpu_asr._MODEL_LAYOUTS[model_name]

    for relative in layout.required_files:
        assert relative in PINNED_MODEL_FILES[model_name].files


# Every file of the Granite Speech 5.0 TurboCTC repository, as the Hugging
# Face API listed it on 2026-09-19 (revision e6e3b4d). It carries all three
# precisions of the same single-file graph, so the allow-patterns decide
# whether the download is 552 MB or 3.4 GB.
_GRANITE_CTC_REPOSITORY_FILES = (
    ".gitattributes",
    "README.md",
    "config.json",
    "conversion/benchmark_granite_speech5_onnx.py",
    "conversion/convert_granite_speech5_onnx_precision.py",
    "conversion/export_granite_speech5_onnx.py",
    "conversion/validate_granite_speech5_onnx.py",
    "generation_config.json",
    "onnx/model.onnx",
    "onnx/model_fp16.onnx",
    "onnx/model_int8.onnx",
    "preprocessor_config.json",
    "processor_config.json",
    "reports/benchmark_fp16_cpu.json",
    "reports/benchmark_fp16_dml.json",
    "reports/benchmark_fp32_12t.json",
    "reports/benchmark_fp32_dml.json",
    "reports/benchmark_int8_12t.json",
    "reports/benchmark_int8_dml.json",
    "reports/model.export.json",
    "reports/model_fp16.conversion.json",
    "reports/model_int8.conversion.json",
    "reports/validation.json",
    "reports/validation_fp16.json",
    "reports/validation_int8.json",
    "tokenizer.json",
    "tokenizer_config.json",
)


def test_granite_ctc_fetches_the_int8_graph_and_neither_of_the_other_two():
    """`onnx/*.onnx` would have matched all three graphs.

    The fp32 graph alone is 1.89 GB against the 552 MB the app actually
    downloads, and nothing would have reported the waste -- the model loads
    either way.
    """
    fetched = set(PINNED_MODEL_FILES[GRANITE_CTC_MODEL_SIZE].files)
    assert fetched <= set(_GRANITE_CTC_REPOSITORY_FILES)

    assert "onnx/model_int8.onnx" in fetched
    assert "onnx/model.onnx" not in fetched
    assert "onnx/model_fp16.onnx" not in fetched
    # The conversion scripts and the parity reports are not part of the model.
    assert not {
        name for name in fetched if name.startswith(("conversion/", "reports/"))
    }


# --------------------------------------------------------------------------
# Fluid Speech Pro
#
# FluidVoice Labs' own ONNX repository, fetched at one pinned commit. Besides
# the int8 pair onnx-asr loads it carries fp32 copies, "clean mode" graphs and
# sherpa-onnx's separate decoder and joiner, so every file is named.

_FLUID_REVISION = "fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581"
_FLUID_FILES = {
    "config.json": b'{"model_type": "nemo-conformer-tdt", "features_size": 128}',
    "vocab.txt": b"<unk> 0\n\xe2\x96\x81t 1\n<blk> 8192\n",
    "encoder-model.int8.onnx": b"encoder graph bytes",
    "encoder-model.int8.onnx.data": b"encoder weights",
    "decoder_joint-model.int8.onnx": b"decoder graph bytes",
    "decoder_joint-model.int8.onnx.data": b"decoder weights",
}
# The repository's file list at `_FLUID_REVISION` (2026-11-25).
_FLUID_REPOSITORY_FILES = (
    ".gitattributes",
    "LICENSE",
    "NOTICE",
    "README.md",
    "config.json",
    "decoder.clean.int8.onnx",
    "decoder.clean.onnx",
    "decoder.int8.onnx",
    "decoder.int8.onnx.data",
    "decoder.onnx",
    "decoder.onnx.data",
    "decoder_joint-model.clean.int8.onnx",
    "decoder_joint-model.clean.onnx",
    "decoder_joint-model.int8.onnx",
    "decoder_joint-model.int8.onnx.data",
    "decoder_joint-model.onnx",
    "decoder_joint-model.onnx.data",
    "encoder-model.clean.int8.onnx",
    "encoder-model.clean.onnx",
    "encoder-model.int8.onnx",
    "encoder-model.int8.onnx.data",
    "encoder-model.onnx",
    "encoder-model.onnx.data",
    "joiner.clean.int8.onnx",
    "joiner.clean.onnx",
    "joiner.int8.onnx",
    "joiner.int8.onnx.data",
    "joiner.onnx",
    "joiner.onnx.data",
    "vocab.txt",
)


def _write_fluid_download(model_dir: Path) -> Path:
    """The folder a completed download leaves, at the path it writes to."""
    root = local_webgpu_asr.webgpu_download_destination(
        FLUID_SPEECH_PRO_MODEL_SIZE, str(model_dir)
    )
    assert root is not None
    for relative, data in _FLUID_FILES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def _record_hub_downloads(monkeypatch, calls: list) -> None:
    """Replace the real hub's `snapshot_download` only: the progress hook
    builds its tqdm class from `huggingface_hub.utils`, which a stand-in
    module in `sys.modules` would not have."""
    import huggingface_hub

    _pin_fake_hub_files(monkeypatch)

    def fake_snapshot_download(repo_id, **kwargs):
        calls.append((repo_id, kwargs))
        _materialise_required_files(
            repo_id, kwargs["local_dir"], kwargs.get("allow_patterns")
        )
        return kwargs["local_dir"]

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake_snapshot_download)


@pytest.mark.parametrize("with_progress_hook", [False, True])
def test_fluid_speech_pro_is_fetched_at_its_pinned_revision(
    monkeypatch, tmp_path, with_progress_hook
):
    """The repository is days old: `main` can be replaced by different files
    under the same names at any time, and the app would load whatever it
    found. Every road goes through `download_model_snapshot` -- the download
    worker with a progress hook, the transcriber's own load path and
    `scripts/download_model.py` without one -- so both calls are checked
    there."""
    from stt_app.transcriber.local_faster_whisper import download_model_snapshot

    calls: list = []
    _record_hub_downloads(monkeypatch, calls)

    download_model_snapshot(
        FLUID_SPEECH_PRO_MODEL_SIZE,
        str(tmp_path),
        progress_hook=(lambda _done, _total, _transferred: None)
        if with_progress_hook
        else None,
    )

    repo_id, kwargs = calls[0]
    assert repo_id == "FluidVoice-Labs/fluid-speech-pro-onnx"
    assert kwargs["revision"] == _FLUID_REVISION
    assert tmp_path / "fluid-speech-pro-onnx" in Path(kwargs["local_dir"]).parents
    assert ("tqdm_class" in kwargs) is with_progress_hook


_GRANITE_5_0_REVISION = "a9cf1d13d045d65813b4bc80bde8fdd62db4c35c"


def test_granite_5_0_2b_is_fetched_at_its_pinned_revision(monkeypatch, tmp_path):
    """IBM's export has two commits and the measurements describe the head;
    pinned like Fluid's so a later push cannot change what the app runs."""
    calls: list = []
    _record_hub_downloads(monkeypatch, calls)

    download_webgpu_model_snapshot("granite-speech-5.0-2b", str(tmp_path))

    repo_id, kwargs = calls[0]
    assert repo_id == "ibm-granite/granite-speech-5.0-2b-ONNX"
    assert kwargs["revision"] == _GRANITE_5_0_REVISION


def test_the_multilingual_turboctc_is_fetched_at_its_pinned_revision(
    monkeypatch, tmp_path
):
    """The owner's export is pinned like Fluid's: a later push to the
    repository cannot change what the app runs, and no mirror is asked."""
    calls: list = []
    _record_hub_downloads(monkeypatch, calls)

    download_webgpu_model_snapshot(GRANITE_CTC_MODEL_SIZE, str(tmp_path))

    repo_id, kwargs = calls[0]
    assert repo_id == "qwertz92/granite-speech-5.0-470m-turboctc-multilingual-onnx"
    assert kwargs["revision"] == "208430c2b4f47a7211e6984fbee9f790fac92e60"


def test_fluid_speech_pro_fetches_only_the_int8_pair_onnx_asr_runs():
    """The repository also carries fp32 copies (2.67 GB), clean-mode graphs and
    sherpa-onnx's decoder and joiner; about 801 MB of its 3.6 GB are what
    onnx-asr loads. The names are exact, so a file added to the repository
    later cannot widen the download."""
    layout = local_webgpu_asr._MODEL_LAYOUTS[FLUID_SPEECH_PRO_MODEL_SIZE]
    fetched = set(PINNED_MODEL_FILES[FLUID_SPEECH_PRO_MODEL_SIZE].files)
    assert fetched <= set(_FLUID_REPOSITORY_FILES)

    # README.md and `.gitattributes` are not fetched: a ModelScope copy
    # replaces the one and rewrites the other, so neither can be checked
    # against the pinned commit's hash table.
    assert fetched == set(_FLUID_FILES) | {"LICENSE", "NOTICE"}
    assert set(layout.required_files) == set(_FLUID_FILES)


@pytest.mark.parametrize("model_name", LOCAL_ONNX_MODEL_SIZES)
def test_a_pinned_model_fetches_exactly_the_files_its_hash_table_names(model_name):
    """The Hub path and the mirror path must install the same file set: the
    mirror can only install files whose SHA-256 the table holds, so a file
    the Hub fetched beyond the table would be missing after a mirror
    download, and a table entry the Hub skipped would never be checked."""
    layout = local_webgpu_asr._MODEL_LAYOUTS[model_name]

    assert all(
        not set(path) & set("*?[") for path in PINNED_MODEL_FILES[model_name].files
    )
    assert set(layout.required_files) <= set(PINNED_MODEL_FILES[model_name].files)
    assert local_webgpu_asr.pinned_revision(model_name) == (
        PINNED_MODEL_FILES[model_name].revision
    )


def test_the_inventory_finds_fluid_speech_pro_where_the_download_puts_it(tmp_path):
    root = _write_fluid_download(tmp_path)

    assert (
        resolve_cached_webgpu_model_path(FLUID_SPEECH_PRO_MODEL_SIZE, str(tmp_path))
        == root
    )
    assert FLUID_SPEECH_PRO_MODEL_SIZE in find_cached_webgpu_models(str(tmp_path))

    (root / "encoder-model.int8.onnx.data").unlink()

    assert (
        resolve_cached_webgpu_model_path(FLUID_SPEECH_PRO_MODEL_SIZE, str(tmp_path))
        is None
    )
    assert FLUID_SPEECH_PRO_MODEL_SIZE not in find_cached_webgpu_models(str(tmp_path))


def test_deleting_fluid_speech_pro_removes_its_folder(tmp_path):
    from stt_app.transcriber.local_faster_whisper import delete_cached_model

    root = _write_fluid_download(tmp_path)

    assert delete_cached_model(FLUID_SPEECH_PRO_MODEL_SIZE, str(tmp_path)) == 1
    assert not root.exists()


def test_explicit_cpu_policy_does_not_report_failed_gpu_fallback():
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="granite-speech-5.0-2b",
        language_mode="en",
        device="cpu",
    )

    transcriber._set_runtime_status("cpu", False, [])

    assert transcriber.runtime_status_text() == (
        "ONNX runtime active on CPU (selected device policy)."
    )
    assert "CPU device policy is selected" in transcriber.runtime_warning
    assert "fallback was not available" not in transcriber.runtime_status_text()


def test_webgpu_transcriber_reuses_process_and_reports_cpu_fallback(
    monkeypatch,
    tmp_path,
):
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    fake_process = _FakeProcess()
    commands = []
    messages = [
        {
            "ok": True,
            "device": "cpu",
            "gpuAvailable": False,
            "fallbackErrors": [
                "webgpu: Failed to create WebGPU session",
                "dml: DirectML is unavailable",
            ],
        },
        {
            "id": 1,
            "ok": True,
            "text": "hello world",
            "device": "cpu",
            "gpuAvailable": False,
            "fallbackErrors": [
                "webgpu: Failed to create WebGPU session",
                "dml: DirectML is unavailable",
            ],
        },
    ]

    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_ensure_snapshot",
        lambda self: tmp_path,
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_start_reader_threads",
        lambda self, process: None,
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_read_json_message",
        lambda self, state, deadline: messages.pop(0),
    )
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node_path, runner, **_kwargs: None,
    )
    monkeypatch.setattr(
        local_webgpu_asr.subprocess,
        "Popen",
        lambda command, **kwargs: commands.append(command) or fake_process,
    )

    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026",
        language_mode="en",
        device="cpu",
        node_path="node",
        runner_path=runner,
    )
    progress: list[str] = []
    transcriber.set_progress_callback(progress.append)

    assert transcriber.runtime_start_ms_total == 0
    try:
        text = transcriber.transcribe_batch(b"RIFF")
        assert transcriber.is_model_loaded is True
    finally:
        transcriber.close()

    assert text == "hello world"
    # The controller reads these to log the load apart from the transcription.
    assert isinstance(transcriber.runtime_start_ms_total, int)
    assert transcriber.runtime_device == "cpu"
    assert transcriber.gpu_available is False
    assert "CPU" in transcriber.runtime_warning
    assert "webgpu: Failed to create WebGPU session" in transcriber.runtime_details_text
    assert "DirectML is unavailable" in transcriber.runtime_warning
    assert any("Starting ONNX runtime" in item for item in progress)
    assert any("ONNX runtime active on CPU" in item for item in progress)
    assert commands
    assert commands[0][commands[0].index("--device") + 1] == "cpu"
    assert commands[0][commands[0].index("--dtype") + 1] == "q4"
    requests = [
        json.loads(line)
        for line in fake_process.stdin.getvalue().splitlines()
        if line.strip()
    ]
    assert requests[0]["command"] == "transcribe"
    assert requests[0]["language"] == "en"
    assert Path(requests[0]["audioPath"]).exists() is False
    assert requests[-1]["command"] == "shutdown"


def test_granite_5_0_2b_transcriber_passes_q4_precision_to_node(
    monkeypatch,
    tmp_path,
):
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    fake_process = _FakeProcess()
    commands = []
    messages = [
        {"ok": True, "device": "cpu", "gpuAvailable": False},
    ]

    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_ensure_snapshot",
        lambda self: tmp_path,
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_start_reader_threads",
        lambda self, process: None,
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_read_json_message",
        lambda self, state, deadline: messages.pop(0),
    )
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node_path, runner, **_kwargs: None,
    )
    monkeypatch.setattr(
        local_webgpu_asr.subprocess,
        "Popen",
        lambda command, **kwargs: commands.append(command) or fake_process,
    )

    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="granite-speech-5.0-2b",
        language_mode="en",
        device="cpu",
        node_path="node",
        runner_path=runner,
    )
    try:
        transcriber.preload_model()
    finally:
        transcriber.close()

    assert commands
    assert commands[0][commands[0].index("--dtype") + 1] == "q4"


def test_webgpu_transcriber_closes_process_when_startup_response_fails(
    monkeypatch,
    tmp_path,
):
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    fake_process = _FakeProcess()

    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_ensure_snapshot",
        lambda self: tmp_path,
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_start_reader_threads",
        lambda self, process: None,
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_read_json_message",
        lambda self, state, deadline: (_ for _ in ()).throw(
            local_webgpu_asr.TranscriptionError("startup timeout")
        ),
    )
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node_path, runner, **_kwargs: None,
    )
    monkeypatch.setattr(
        local_webgpu_asr.subprocess,
        "Popen",
        lambda command, **kwargs: fake_process,
    )

    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026",
        language_mode="en",
        node_path="node",
        runner_path=runner,
    )

    with pytest.raises(local_webgpu_asr.TranscriptionError, match="startup timeout"):
        transcriber.preload_model()

    assert fake_process.wait_calls == 1
    assert fake_process.terminated is True
    assert fake_process.stdin.getvalue() == ""
    assert transcriber.is_model_loaded is False


def test_webgpu_transcriber_restarts_after_auto_cpu_fallback(
    monkeypatch,
    tmp_path,
):
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    fake_process = _FakeProcess()
    messages = [
        {
            "ok": True,
            "device": "cpu",
            "gpuAvailable": False,
            "fallbackErrors": [
                "webgpu: adapter unavailable after resume",
                "dml: DirectML is unavailable",
            ],
        },
        {
            "id": 1,
            "ok": True,
            "text": "hello world",
            "device": "cpu",
            "gpuAvailable": False,
            "fallbackErrors": [
                "webgpu: adapter unavailable after resume",
                "dml: DirectML is unavailable",
            ],
        },
    ]

    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_ensure_snapshot",
        lambda self: tmp_path,
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_start_reader_threads",
        lambda self, process: None,
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_read_json_message",
        lambda self, state, deadline: messages.pop(0),
    )
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node_path, runner, **_kwargs: None,
    )
    monkeypatch.setattr(
        local_webgpu_asr.subprocess,
        "Popen",
        lambda command, **kwargs: fake_process,
    )

    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026",
        language_mode="en",
        device="auto",
        node_path="node",
        runner_path=runner,
    )
    progress: list[str] = []
    transcriber.set_progress_callback(progress.append)

    text = transcriber.transcribe_batch(b"RIFF")

    assert text == "hello world"
    assert transcriber.runtime_device == "cpu"
    assert transcriber.is_model_loaded is False
    assert fake_process.wait_calls == 1
    requests = [
        json.loads(line)
        for line in fake_process.stdin.getvalue().splitlines()
        if line.strip()
    ]
    assert requests[-1] == {"command": "shutdown"}
    assert any("restarting before the next request" in item for item in progress)


def test_json_reader_uses_process_local_queue_and_absolute_deadline():
    transcriber = LocalOnnxWebGpuTranscriber(model_size="cohere-transcribe-03-2026")
    stale_process = _FakeProcess()
    current_process = _FakeProcess()
    stale = local_webgpu_asr._NodeProcessState(
        stale_process,
        queue.Queue(),
        deque(maxlen=local_webgpu_asr._STDERR_MAX_LINES),
    )
    current = local_webgpu_asr._NodeProcessState(
        current_process,
        queue.Queue(),
        deque(maxlen=local_webgpu_asr._STDERR_MAX_LINES),
    )
    stale.stdout_queue.put('{"id": 1, "ok": true}')
    current.stdout_queue.put('{"id": 2, "ok": true}')

    message = transcriber._read_json_message(current, time.monotonic() + 0.2)

    assert message["id"] == 2
    assert stale.stdout_queue.qsize() == 1

    started = time.monotonic()
    with pytest.raises(TranscriptionError, match="Timed out"):
        transcriber._read_json_message(current, time.monotonic() + 0.02)
    assert time.monotonic() - started < 0.2


def test_reader_retains_only_bounded_process_local_stderr():
    transcriber = LocalOnnxWebGpuTranscriber(model_size="cohere-transcribe-03-2026")
    process = _FakeProcess()
    process.stdout = io.StringIO('{"ok": true}\n')
    process.stderr = io.StringIO(
        "".join(f"diagnostic-{index}\n" for index in range(400))
    )
    state = local_webgpu_asr._NodeProcessState(
        process,
        queue.Queue(),
        deque(maxlen=local_webgpu_asr._STDERR_MAX_LINES),
    )

    transcriber._start_reader_threads(state)
    assert transcriber._read_json_message(state, time.monotonic() + 1)["ok"] is True
    deadline = time.monotonic() + 1
    while len(state.stderr_lines) < local_webgpu_asr._STDERR_MAX_LINES:
        assert time.monotonic() < deadline
        time.sleep(0.001)

    assert len(state.stderr_lines) == local_webgpu_asr._STDERR_MAX_LINES
    assert state.stderr_lines[0] == "diagnostic-144"
    assert state.stderr_lines[-1] == "diagnostic-399"
    assert "diagnostic-388" in transcriber._stderr_tail(state)
    assert "diagnostic-387" not in transcriber._stderr_tail(state)


def test_a_cancel_stops_waiting_for_the_child_and_kills_it(monkeypatch, tmp_path):
    """Cancel used to do nothing here: the request had already been written, so
    the Node child kept transcribing -- CPU busy, model still in memory -- while
    the parent blocked on the response. Killing it is what actually stops the
    work."""
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    process = _FakeProcess()
    read_count = 0

    def fake_read(self, state, deadline):
        nonlocal read_count
        read_count += 1
        if read_count == 1:  # startup handshake
            return {"ok": True, "device": "cpu", "gpuAvailable": False}
        # Reproduce the real reader's cancel poll rather than blocking forever.
        self._raise_if_canceled()
        raise AssertionError("the cancelled wait must not reach the response")

    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber, "_ensure_snapshot", lambda self: tmp_path
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber, "_start_reader_threads", lambda self, state: None
    )
    monkeypatch.setattr(LocalOnnxWebGpuTranscriber, "_read_json_message", fake_read)
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node_path, runner, **_kwargs: None,
    )
    monkeypatch.setattr(
        local_webgpu_asr.subprocess, "Popen", lambda command, **kwargs: process
    )
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026",
        device="cpu",
        node_path="node",
        runner_path=runner,
    )
    # Cancel only once the request is in flight -- that is the case the fix is
    # about; a cancel before it is covered by the next test.
    transcriber.set_cancel_check(lambda: "transcribe" in process.stdin.getvalue())

    with pytest.raises(TranscriptionCanceled):
        transcriber.transcribe_batch(b"RIFF")

    assert process.stdin.getvalue().count("transcribe") == 1
    assert process.terminated is True
    assert transcriber._process_state is None


def test_a_cancel_before_the_request_starts_no_child(monkeypatch, tmp_path):
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    started: list[object] = []
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node_path, runner, **_kwargs: started.append(runner),
    )

    def _no_child(*_args, **_kwargs):
        raise AssertionError("a canceled job must not spawn the Node runtime")

    # Sandboxed on purpose: without this a regression would launch a real
    # Node process instead of failing, and the assertion below only observes
    # a proxy for that.
    monkeypatch.setattr(local_webgpu_asr.subprocess, "Popen", _no_child)
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026",
        device="cpu",
        node_path="node",
        runner_path=runner,
    )
    transcriber.set_cancel_check(lambda: True)

    with pytest.raises(TranscriptionCanceled):
        transcriber.transcribe_batch(b"RIFF")

    assert started == []


def test_the_response_reader_polls_the_cancel_check():
    transcriber = LocalOnnxWebGpuTranscriber(model_size="cohere-transcribe-03-2026")
    process = _FakeProcess()
    state = local_webgpu_asr._NodeProcessState(
        process,
        queue.Queue(),
        deque(maxlen=local_webgpu_asr._STDERR_MAX_LINES),
    )
    transcriber.set_cancel_check(lambda: True)
    started = time.monotonic()
    with pytest.raises(TranscriptionCanceled):
        transcriber._read_json_message(state, time.monotonic() + 30)
    # Not a timeout: it returns immediately rather than after the deadline.
    assert time.monotonic() - started < 1.0


def test_the_reader_keeps_polling_while_it_waits_not_only_on_entry():
    """A check that is already true on entry proves only the first poll.

    The real case is a Cancel pressed *during* a transcription that has been
    running for seconds: the check turns true long after the reader started
    waiting, and it is the per-iteration poll that has to notice.
    """
    transcriber = LocalOnnxWebGpuTranscriber(model_size="cohere-transcribe-03-2026")
    state = local_webgpu_asr._NodeProcessState(
        _FakeProcess(),
        queue.Queue(),
        deque(maxlen=local_webgpu_asr._STDERR_MAX_LINES),
    )
    polls = []

    def cancel_after_three_polls() -> bool:
        polls.append(1)
        return len(polls) > 3

    transcriber.set_cancel_check(cancel_after_three_polls)

    started = time.monotonic()
    with pytest.raises(TranscriptionCanceled):
        transcriber._read_json_message(state, time.monotonic() + 30)
    elapsed = time.monotonic() - started

    assert len(polls) == 4
    # Four iterations of the 0.25 s queue poll, nowhere near the 30 s deadline.
    assert 0.5 < elapsed < 5.0


def test_a_cancel_reaches_the_real_reader_and_kills_the_child(monkeypatch, tmp_path):
    """The same case as above, through the unmocked read path.

    ``test_a_cancel_stops_waiting_for_the_child_and_kills_it`` replaces
    ``_read_json_message`` entirely, so it can only prove what the caller does
    with the exception. Here the handshake is answered through the real queue
    and the transcribe response never arrives, which is what a running
    transcription looks like from the parent side.
    """
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    process = _FakeProcess()

    def answer_handshake(self, state):
        state.stdout_queue.put(
            json.dumps({"ok": True, "device": "cpu", "gpuAvailable": False})
        )

    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber, "_ensure_snapshot", lambda self: tmp_path
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber, "_start_reader_threads", answer_handshake
    )
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node_path, runner, **_kwargs: None,
    )
    monkeypatch.setattr(
        local_webgpu_asr.subprocess, "Popen", lambda command, **kwargs: process
    )
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026",
        device="cpu",
        node_path="node",
        runner_path=runner,
    )
    transcriber.request_timeout_s = 30
    transcriber.set_cancel_check(lambda: "transcribe" in process.stdin.getvalue())

    started = time.monotonic()
    with pytest.raises(TranscriptionCanceled):
        transcriber.transcribe_batch(b"RIFF")

    assert time.monotonic() - started < 5.0
    assert process.stdin.getvalue().count("transcribe") == 1
    assert process.terminated is True
    assert transcriber._process_state is None


def test_protocol_timeout_kills_child_and_next_request_starts_fresh(
    monkeypatch,
    tmp_path,
):
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    processes = [_FakeProcess(), _FakeProcess()]
    process_iter = iter(processes)
    read_count = 0

    def fake_read(self, state, deadline):
        nonlocal read_count
        read_count += 1
        if read_count in {1, 3}:
            return {"ok": True, "device": "cpu", "gpuAvailable": False}
        if read_count == 2:
            raise local_webgpu_asr._RuntimeProtocolError("request timeout")
        return {"id": 2, "ok": True, "text": "recovered"}

    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_ensure_snapshot",
        lambda self: tmp_path,
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_start_reader_threads",
        lambda self, state: None,
    )
    monkeypatch.setattr(LocalOnnxWebGpuTranscriber, "_read_json_message", fake_read)
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node_path, runner, **_kwargs: None,
    )
    monkeypatch.setattr(
        local_webgpu_asr.subprocess,
        "Popen",
        lambda command, **kwargs: next(process_iter),
    )
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026",
        device="cpu",
        node_path="node",
        runner_path=runner,
    )

    with pytest.raises(TranscriptionError, match="request timeout"):
        transcriber.transcribe_batch(b"RIFF")
    assert processes[0].terminated is True
    assert processes[0].stdin.getvalue().count("transcribe") == 1

    try:
        assert transcriber.transcribe_batch(b"RIFF") == "recovered"
    finally:
        transcriber.close()

    assert processes[1].stdin.getvalue().count("transcribe") == 1
    assert '"id": 2' in processes[1].stdin.getvalue()


def test_node_wav_and_protocol_parsers_reject_malformed_bounds(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed.")
    runner = (
        Path(local_webgpu_asr.__file__).resolve().parents[1] / "webgpu_asr_runner.mjs"
    )
    valid = tmp_path / "valid.wav"
    with wave.open(str(valid), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16_000)
        wav_file.writeframes(b"\x01\x00" * 160)
    truncated = tmp_path / "truncated.wav"
    malformed = bytearray(valid.read_bytes())
    data_offset = malformed.index(b"data")
    declared_size = int.from_bytes(
        malformed[data_offset + 4 : data_offset + 8], "little"
    )
    malformed[data_offset + 4 : data_offset + 8] = (declared_size + 100).to_bytes(
        4, "little"
    )
    truncated.write_bytes(malformed)

    script = """
      import { pathToFileURL } from 'node:url';
      const runtime = await import(pathToFileURL(process.argv[1]).href);
      const result = {};
      result.validSamples = runtime.decodeWavFile(process.argv[2], 16000).length;
      try { runtime.decodeWavFile(process.argv[3], 16000); }
      catch (error) { result.wavError = String(error.message); }
      result.command = runtime.parseProtocolRequestLine('{"command":"shutdown"}').command;
      try { runtime.parseProtocolRequestLine('[]'); }
      catch (error) { result.protocolError = String(error.message); }
      console.log(JSON.stringify(result));
    """
    completed = subprocess.run(
        [
            node,
            "--input-type=module",
            "-e",
            script,
            str(runner),
            str(valid),
            str(truncated),
        ],
        check=True,
        capture_output=True,
        text=True,
        # A bound against a hang, not a speed claim: the probe takes 0.05 s on
        # a desktop, and 10 s ran out once on a fresh CI VM whose first Node
        # start of the session was still being scanned (run 34026331715).
        timeout=60,
    )
    result = json.loads(completed.stdout)

    assert result["validSamples"] == 160
    assert "exceeds the file bounds" in result["wavError"]
    assert result["command"] == "shutdown"
    assert result["protocolError"] == "Protocol request must be a JSON object."


# Data1 of a KSDATAFORMAT_SUBTYPE_* GUID is the format tag; these 12 bytes are
# the fixed tail every basic audio subtype shares
# (xxxxxxxx-0000-0010-8000-00AA00389B71).
_KSDATAFORMAT_GUID_TAIL = struct.pack("<HH", 0x0000, 0x0010) + bytes(
    (0x80, 0x00, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71)
)
_WAV_FLOAT_SAMPLES = (0.001, 0.5, -0.5, 0.999, -0.999, 0.0)


def _wav_fmt_base(format_tag: int, bits_per_sample: int) -> bytes:
    """The 16-byte WAVEFORMATEX every fixture starts with (mono, 16 kHz)."""
    block_align = bits_per_sample // 8
    return struct.pack(
        "<HHIIHH",
        format_tag,
        1,
        16_000,
        16_000 * block_align,
        block_align,
        bits_per_sample,
    )


def _wav_bytes(fmt_body: bytes, data_body: bytes) -> bytes:
    """Wrap one fmt body and one data body into a RIFF/WAVE file."""
    data_chunk = b"data" + struct.pack("<I", len(data_body)) + data_body
    if len(data_body) % 2:
        data_chunk += b"\x00"
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt_body)) + fmt_body + data_chunk
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _float32_payload() -> bytes:
    return b"".join(struct.pack("<f", value) for value in _WAV_FLOAT_SAMPLES)


def _pcm16_payload() -> tuple[bytes, list[float]]:
    """int16 samples plus the float values a correct decode must return.

    Every k/32768 with |k| <= 32768 is exact in float32, so comparing against
    the decoder's `Float32Array` output is an equality, not a tolerance.
    """
    values = [
        max(-32768, min(32767, round(value * 32768))) for value in _WAV_FLOAT_SAMPLES
    ]
    payload = b"".join(struct.pack("<h", value) for value in values)
    return payload, [max(-1.0, value / 32768) for value in values]


def _decode_wavs_with_node(directory: Path, names: list[str]) -> dict[str, dict]:
    """Decode `<name>.wav` for each name with the module's real `decodeWavFile`.

    One Node process for the whole set. Importing the runner through
    `pathToFileURL` loads no model and reaches no network: the Transformers.js
    import sits inside `loadRuntimeDependencies`, which this never calls. Each
    entry answers `{"samples": [...]}` or `{"error": "..."}`.
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed.")
    runner = (
        Path(local_webgpu_asr.__file__).resolve().parents[1] / "webgpu_asr_runner.mjs"
    )
    script = """
      import { pathToFileURL } from 'node:url';
      const runtime = await import(pathToFileURL(process.argv[1]).href);
      const directory = process.argv[2];
      const result = {};
      for (const name of JSON.parse(process.argv[3])) {
        try {
          const decoded = runtime.decodeWavFile(directory + '/' + name + '.wav', 16000);
          result[name] = { samples: Array.from(decoded) };
        } catch (error) {
          result[name] = { error: String(error.message) };
        }
      }
      console.log(JSON.stringify(result));
    """
    completed = subprocess.run(
        [
            node,
            "--input-type=module",
            "-e",
            script,
            str(runner),
            str(directory),
            json.dumps(names),
        ],
        check=True,
        capture_output=True,
        text=True,
        # A bound against a hang, not a speed claim, for the same reason as the
        # probe above: 0.05 s on a desktop, and 10 s once ran out on a CI VM.
        timeout=60,
    )
    return json.loads(completed.stdout)


def test_an_extensible_wav_is_decoded_by_its_subformat_not_by_its_format_tag(tmp_path):
    """Format tag 0xFFFE says only "the encoding is in the SubFormat GUID".

    The decoder counted WAVE_FORMAT_EXTENSIBLE as integer PCM and never read
    the SubFormat, so a 32-bit IEEE-float file -- what several recorders and
    conversion tools write -- was decoded as int32: 0.001 came back as
    0.4571250081062317, an error of 0.503 on that sample. The app's own
    recordings are classic PCM, but the Import Audio tab and the benchmark
    hand the user's own file to this decoder unchanged.
    """
    pcm16_payload, pcm16_expected = _pcm16_payload()
    fixtures = {
        "classic_float": _wav_bytes(_wav_fmt_base(3, 32), _float32_payload()),
        "extensible_float": _wav_bytes(
            _wav_fmt_base(0xFFFE, 32)
            + struct.pack("<HHI", 22, 32, 0)
            + struct.pack("<I", 3)
            + _KSDATAFORMAT_GUID_TAIL,
            _float32_payload(),
        ),
        "extensible_pcm16": _wav_bytes(
            _wav_fmt_base(0xFFFE, 16)
            + struct.pack("<HHI", 22, 16, 0)
            + struct.pack("<I", 1)
            + _KSDATAFORMAT_GUID_TAIL,
            pcm16_payload,
        ),
    }
    for name, payload in fixtures.items():
        (tmp_path / f"{name}.wav").write_bytes(payload)

    decoded = _decode_wavs_with_node(tmp_path, sorted(fixtures))

    assert "error" not in decoded["extensible_float"], decoded["extensible_float"]
    classic = decoded["classic_float"]["samples"]
    assert (
        max(
            abs(left - right)
            for left, right in zip(classic, _WAV_FLOAT_SAMPLES, strict=True)
        )
        < 1e-6
    )
    extensible = decoded["extensible_float"]["samples"]
    assert (
        max(abs(left - right) for left, right in zip(extensible, classic, strict=True))
        < 1e-6
    )
    assert decoded["extensible_pcm16"]["samples"] == pcm16_expected


def test_a_malformed_extensible_wav_header_is_rejected_rather_than_guessed(tmp_path):
    """Three headers whose real encoding cannot be read, so none is assumed.

    Each of them decoded silently before: the format tag alone said "PCM", the
    sample width said 32 or 16 bits, and whatever the bytes happened to be was
    handed to the model as audio.
    """
    pcm16_payload, _pcm16_expected = _pcm16_payload()
    fixtures = {
        # fmt is 26 bytes: the extension is declared as 22 bytes and only eight
        # of them are present, so the SubFormat GUID is not in the file at all.
        "truncated_extension": _wav_bytes(
            _wav_fmt_base(0xFFFE, 32) + struct.pack("<HHI", 22, 32, 0) + b"\x00\x00",
            _float32_payload(),
        ),
        # A full 40-byte fmt chunk that declares no extension.
        "short_cb_size": _wav_bytes(
            _wav_fmt_base(0xFFFE, 32)
            + struct.pack("<HHI", 0, 32, 0)
            + struct.pack("<I", 3)
            + _KSDATAFORMAT_GUID_TAIL,
            _float32_payload(),
        ),
        # KSDATAFORMAT_SUBTYPE_ADPCM: a real subtype this decoder cannot read.
        "unknown_subformat": _wav_bytes(
            _wav_fmt_base(0xFFFE, 16)
            + struct.pack("<HHI", 22, 16, 0)
            + struct.pack("<I", 2)
            + _KSDATAFORMAT_GUID_TAIL,
            pcm16_payload,
        ),
    }
    for name, payload in fixtures.items():
        (tmp_path / f"{name}.wav").write_bytes(payload)

    decoded = _decode_wavs_with_node(tmp_path, sorted(fixtures))

    assert "extensible fmt chunk" in decoded["truncated_extension"].get("error", "")
    assert "extensible fmt extension" in decoded["short_cb_size"].get("error", "")
    assert "Unsupported WAV SubFormat: 2" in decoded["unknown_subformat"].get(
        "error", ""
    )


def _probe_imports(monkeypatch) -> set[str]:
    """The package names `_run_transformers_import_probe` actually imports."""
    captured: list[list[str]] = []

    def fake_run(command, **_kwargs):
        captured.append(list(command))
        raise AssertionError("the probe must not be executed here")

    monkeypatch.setattr(local_webgpu_asr.subprocess, "run", fake_run)
    with pytest.raises(AssertionError):
        local_webgpu_asr._run_transformers_import_probe("node", Path("."))
    script = _strip_js_comments(captured[0][-1])
    return set(_IMPORT_SPECIFIER.findall(script))


BACKTICK = chr(96)

# A tiny JS lexer, because a bare pattern reads comments, template literals
# and regex literals as code: a commented-out `import "old-pkg"`, an error
# message containing ` from "..."`, and a regex holding `/*` all changed what
# the scan found. Strings are kept -- the specifier lives in one -- while
# comments, template literals and regex literals are blanked.
#
# The regex-literal alternative must come *before* the comment ones, or
# `/[/*]/` starts a block comment that swallows the file up to the next `*/`.
# A leading `/` is a regex only where an expression may start, which is what
# the single-character lookbehind approximates; after an operand it is
# division and is left alone.
_JS_TOKEN = re.compile(
    r'"(?:[^"\\\n]|\\.)*"'
    r"|'(?:[^'\\\n]|\\.)*'"
    r"|`(?:[^`\\]|\\.)*`"
    r"|(?<=[=(,:\[!&|?{};])[ \t]*"
    r"/(?:[^/\\\n\[]|\\.|\[(?:[^\]\\]|\\.)*\])+/[gimsuyvd]*"
    r"|//[^\n]*"
    r"|/\*[\s\S]*?\*/",
)


def _strip_js_comments(source: str) -> str:
    """Blank comments, template literals and regex literals; keep strings."""

    def replace(match: re.Match[str]) -> str:
        text = match.group(0)
        stripped = text.lstrip(" \t")
        if stripped.startswith(("//", "/*")):
            # Spaces, not "", so `a/*c*/from "x"` does not become `afrom`.
            return " " * len(text)
        if stripped.startswith("/"):
            return " " * len(text)  # regex literal
        if stripped.startswith("`"):
            return text[: len(text) - len(stripped)] + "``"
        return text

    return _JS_TOKEN.sub(replace, source)


# Every ES-module form that can pull in a package. A single-line
# `import ... from` pattern misses four of them, and the one the runner
# actually uses is the dynamic `import()` -- so a Prettier reflow of that one
# line used to silence the guard completely.
_IMPORT_SPECIFIER = re.compile(
    r"(?:"
    # Named / default / re-export. The middle may span lines but must not
    # cross a statement boundary or contain `(` or a backtick, which is what
    # keeps `export function f() { ... from "x" ... }` out.
    r"(?:^|;)[ \t]*(?:import|export)\s[^;(]*?\sfrom\s*"
    # Side-effect import. Also after `;`, so `import "a"; import "b";` is two.
    r"|(?:^|;)[ \t]*import\s*"
    # Dynamic import(), with any whitespace or newline before the specifier.
    r"|\bimport\s*\(\s*"
    r")"
    r"""['\"]([^'\"]+)['\"]""",
    re.MULTILINE,
)

# Forms kept out of the parametrize list so the test source stays scannable.
_MULTILINE_IMPORT = """import {
  a,
  b,
} from "pkg-b";"""
_MULTILINE_DYNAMIC_IMPORT = """const m = await import(
  "pkg-x"
);"""
_COMMENTED_OUT_IMPORT = """/*
import "old-pkg";
*/
import "pkg-y";"""
_STRING_THAT_LOOKS_LIKE_AN_IMPORT = """export default 1;
const s = " from 'ghost'";"""
# Discriminating on purpose. A URL in a string does not test string handling:
# without it the `//` is eaten as a line comment, but the damage stops at the
# newline and the next line's import is still found. On one line it does.
_COMMENT_MARKER_IN_A_STRING = """const u = "a//b"; import "pkg-u";"""
# Likewise, a template literal inside `export function f()` is already blocked
# by the `(` in the named-import bound, so it proves nothing about blanking.
_TEMPLATE_LITERAL_BANNER = (
    """export const banner = """
    + BACKTICK
    + '''built from "nowhere"'''
    + BACKTICK
    + """;"""
)
# A regex literal holding `/*` starts a block comment for a naive lexer, which
# then swallows everything up to the next real `*/` -- including the import.
_REGEX_WITH_A_COMMENT_MARKER = """const token = /[/*]/;
import "pkg-r";
/* an ordinary block comment further down */"""
_TEMPLATE_LITERAL_FROM = """export function f() {
  return `copied from "not-a-pkg"`;
}"""


def _runner_imports() -> set[str]:
    """The bare package specifiers `webgpu_asr_runner.mjs` imports."""
    runner = (
        Path(local_webgpu_asr.__file__).resolve().parents[1] / "webgpu_asr_runner.mjs"
    )
    source = _strip_js_comments(runner.read_text(encoding="utf-8"))
    specifiers = set(_IMPORT_SPECIFIER.findall(source))
    return {name for name in specifiers if not name.startswith(("node:", ".", "/"))}


def test_the_runtime_probe_only_imports_declared_dependencies(monkeypatch):
    """Probing an undeclared package makes the repair unreachable.

    The probe's failure branch reinstalls the packages (a staged `npm ci`),
    which installs exactly what the lock asks for. `@huggingface/tokenizers`
    and `onnxruntime-node` resolve today only because npm hoists them out of
    `@huggingface/transformers`; probing for them meant that if that hoist ever
    changed, every ONNX dictation would end in "the runtime is not available"
    and the reinstall could never fix it.
    """
    root = Path(__file__).resolve().parents[1]
    declared = set(
        json.loads((root / "package.json").read_text("utf-8"))["dependencies"]
    )
    probed = _probe_imports(monkeypatch)

    # An empty set is a subset of everything, so both halves are asserted.
    assert probed
    assert probed <= declared


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('import { x } from "pkg-a";', {"pkg-a"}),
        (_MULTILINE_IMPORT, {"pkg-b"}),
        ('import "pkg-c";', {"pkg-c"}),
        ('export { z } from "pkg-d";', {"pkg-d"}),
        ('const m = await import("pkg-e");', {"pkg-e"}),
        ('import { readFileSync } from "node:fs";', {"node:fs"}),
        (_MULTILINE_DYNAMIC_IMPORT, {"pkg-x"}),
        ('const m = await import (/* why not */ "pkg-z");', {"pkg-z"}),
        ('import "pkg-1"; import "pkg-2";', {"pkg-1", "pkg-2"}),
        (_COMMENTED_OUT_IMPORT, {"pkg-y"}),
        (_TEMPLATE_LITERAL_FROM, set()),
        (_COMMENT_MARKER_IN_A_STRING, {"pkg-u"}),
        (_TEMPLATE_LITERAL_BANNER, set()),
        (_REGEX_WITH_A_COMMENT_MARKER, {"pkg-r"}),
        (_STRING_THAT_LOOKS_LIKE_AN_IMPORT, set()),
    ],
    ids=[
        "named",
        "multiline",
        "side-effect",
        "re-export",
        "dynamic",
        "builtin",
        "multiline-dynamic",
        "spaced-dynamic-with-comment",
        "two-on-one-line",
        "commented-out",
        "template-literal",
        "comment-marker-in-a-string",
        "template-literal-banner",
        "regex-literal-with-a-comment-marker",
        "string-that-looks-like-an-import",
    ],
)
def test_the_import_scanner_sees_every_module_form(source, expected):
    """The dependency guards below are only as good as this pattern.

    A single-line `import ... from` pattern misses a multi-line named import,
    a side-effect import and a re-export -- three ordinary ways to add the
    dependency the guards exist to catch.
    """
    assert set(_IMPORT_SPECIFIER.findall(_strip_js_comments(source))) == expected


def test_the_runtime_probe_covers_everything_the_runner_imports(monkeypatch):
    """The other direction: a package the runner needs must be probed.

    The probe exists to turn a missing dependency into one actionable message
    instead of a crash mid-dictation, so it has to check the full set.
    """
    needed = _runner_imports()

    assert needed
    assert needed <= _probe_imports(monkeypatch)


def test_a_model_in_the_default_cache_is_found_with_a_model_dir_set(
    tmp_path, monkeypatch
):
    """The ONNX side searched one root while delete spanned two.

    `scripts/download_model.py` writes into the default cache. Setting a Model
    Dir afterwards made the Local tab report the model as missing and the
    preload fetch it again -- and Delete, which always looked in both roots,
    would then remove the copy the scan had never listed. It matters most for
    the default model, which is one of these.
    """
    default_cache = tmp_path / "default-cache"
    model_dir = tmp_path / "model-dir"
    model_dir.mkdir()
    snapshot = _write_required_snapshot(default_cache, PARAKEET_MODEL_SIZE)
    monkeypatch.setattr(
        local_webgpu_asr, "default_hf_cache_dir", lambda: str(default_cache)
    )

    assert local_webgpu_asr.find_cached_webgpu_models(str(model_dir)) == [
        PARAKEET_MODEL_SIZE
    ]
    assert (
        local_webgpu_asr.resolve_cached_webgpu_model_path(
            PARAKEET_MODEL_SIZE, str(model_dir)
        )
        == snapshot
    )
    # ...while the download destination stays the configured Model Dir, so a
    # progress bar still measures the directory a download writes into.
    assert (
        local_webgpu_asr.webgpu_download_destination(
            PARAKEET_MODEL_SIZE, str(model_dir)
        )
        == model_dir / "parakeet-tdt-0.6b-v3-onnx"
    )


def test_a_machine_without_a_gpu_stops_restarting_the_child(monkeypatch, tmp_path):
    """The `auto` policy tries webgpu, then dml on Windows, then cpu, so a
    machine with no usable GPU reports two `fallbackErrors` and `device: cpu`
    for every single request. That made `_should_restart_after_cpu_fallback`
    permanently true and killed the child after *each* transcription, so
    `keep_onnx_model_loaded` -- on by default -- bought nothing on exactly the
    machines that need it most and every dictation paid a fresh Node start plus
    a full ONNX model load. One retry still covers a GPU that was merely busy.
    """
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    processes: list[_FakeProcess] = []

    cpu_fallback = {
        "device": "cpu",
        "gpuAvailable": False,
        "fallbackErrors": [
            "webgpu: no adapter",
            "dml: DirectML is unavailable",
        ],
    }
    messages = [
        {"ok": True, **cpu_fallback},
        {"id": 1, "ok": True, "text": "one", **cpu_fallback},
        {"ok": True, **cpu_fallback},
        {"id": 2, "ok": True, "text": "two", **cpu_fallback},
        {"id": 3, "ok": True, "text": "three", **cpu_fallback},
        {"id": 4, "ok": True, "text": "four", **cpu_fallback},
    ]

    def _spawn(command, **kwargs):
        process = _FakeProcess()
        processes.append(process)
        return process

    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber, "_ensure_snapshot", lambda self: tmp_path
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber, "_start_reader_threads", lambda self, process: None
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_read_json_message",
        lambda self, state, deadline: messages.pop(0),
    )
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node_path, runner, **_kwargs: None,
    )
    monkeypatch.setattr(local_webgpu_asr.subprocess, "Popen", _spawn)

    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026",
        language_mode="en",
        device="auto",
        node_path="node",
        runner_path=runner,
    )

    assert transcriber.transcribe_batch(b"RIFF") == "one"
    assert transcriber.is_model_loaded is False, "the one retry has to happen"

    assert transcriber.transcribe_batch(b"RIFF") == "two"
    assert transcriber.is_model_loaded is True, (
        "the second fallback in a row restarted the child again"
    )
    assert transcriber.transcribe_batch(b"RIFF") == "three"
    assert transcriber.transcribe_batch(b"RIFF") == "four"
    assert transcriber.is_model_loaded is True

    assert len(processes) == 2, (
        f"four transcriptions started {len(processes)} Node processes"
    )
    transcriber.close()


def test_a_gpu_that_comes_back_re_arms_the_retry(monkeypatch, tmp_path):
    """A successful GPU transcription lets the next fallback get a fresh retry."""
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    processes: list[_FakeProcess] = []

    cpu_fallback = {
        "device": "cpu",
        "gpuAvailable": False,
        "fallbackErrors": ["webgpu: adapter busy"],
    }
    on_gpu = {"device": "webgpu", "gpuAvailable": True, "fallbackErrors": []}
    messages = [
        {"ok": True, **cpu_fallback},
        {"id": 1, "ok": True, "text": "one", **cpu_fallback},
        # restart 1
        {"ok": True, **on_gpu},
        {"id": 2, "ok": True, "text": "two", **on_gpu},
        # the adapter goes away again on the next request
        {"id": 3, "ok": True, "text": "three", **cpu_fallback},
        # restart 2
        {"ok": True, **cpu_fallback},
        {"id": 4, "ok": True, "text": "four", **cpu_fallback},
    ]

    def _spawn(command, **kwargs):
        process = _FakeProcess()
        processes.append(process)
        return process

    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber, "_ensure_snapshot", lambda self: tmp_path
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber, "_start_reader_threads", lambda self, process: None
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_read_json_message",
        lambda self, state, deadline: messages.pop(0),
    )
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node_path, runner, **_kwargs: None,
    )
    monkeypatch.setattr(local_webgpu_asr.subprocess, "Popen", _spawn)

    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="cohere-transcribe-03-2026",
        language_mode="en",
        device="auto",
        node_path="node",
        runner_path=runner,
    )

    assert transcriber.transcribe_batch(b"RIFF") == "one"
    assert transcriber.is_model_loaded is False
    assert transcriber.transcribe_batch(b"RIFF") == "two"
    assert transcriber.runtime_device == "webgpu"
    assert transcriber.is_model_loaded is True

    assert transcriber.transcribe_batch(b"RIFF") == "three"
    assert transcriber.is_model_loaded is False, (
        "a fallback after a working GPU has to be retried again"
    )
    assert transcriber.transcribe_batch(b"RIFF") == "four"
    assert len(processes) == 3
    transcriber.close()


def test_the_stdout_reader_finishes_even_when_nobody_drains_it():
    """The queue is bounded at 128 and only `_read_json_message` drains it, so
    a child that keeps writing between requests -- or one discarded after a
    protocol timeout with lines still buffered in the pipe -- parked this
    thread inside `Queue.put` for the rest of the process's life, holding the
    `Popen` and all three pipe handles with it. Every restart leaked another
    set, and the CPU-fallback restart made that once per dictation.
    """
    transcriber = LocalOnnxWebGpuTranscriber(model_size="cohere-transcribe-03-2026")
    lines = [f'{{"id": {index}, "ok": true}}' for index in range(500)]

    class _Process:
        stdout = io.StringIO("\n".join(lines) + "\n")
        stderr = None

    state = local_webgpu_asr._NodeProcessState(
        process=_Process(),
        stdout_queue=queue.Queue(maxsize=128),
        stderr_lines=deque(maxlen=64),
    )

    transcriber._start_reader_threads(state)

    # The thread itself cannot be asserted on: it may well have finished before
    # `threading.enumerate()` is reached. What it leaves behind can. A reader
    # parked in `put` stops at the first 128 lines and the newest never arrives.
    deadline = time.monotonic() + 5.0
    snapshot: list[str] = []
    while time.monotonic() < deadline:
        snapshot = list(state.stdout_queue.queue)
        if snapshot and snapshot[-1] == lines[-1]:
            break
        time.sleep(0.01)

    assert snapshot, "the reader produced nothing at all"
    assert snapshot[-1] == lines[-1], (
        "the newest line never arrived, so the reader is parked in put() with "
        f"the pipe held open; it stopped at {snapshot[-1]!r}"
    )
    assert len(snapshot) == 128, f"the bound was not kept: {len(snapshot)}"
    assert snapshot[0] == lines[-128], (
        f"more than the oldest was dropped: {snapshot[0]!r}"
    )


def _write_node_exe(directory: Path, machine: int) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    executable = directory / "node.exe"
    dos_header = bytearray(64)
    dos_header[:2] = b"MZ"
    struct.pack_into("<I", dos_header, 60, 128)
    executable.write_bytes(
        dos_header + bytes(64) + b"PE\x00\x00" + struct.pack("<H", machine)
    )
    return executable


@pytest.fixture
def windows_node_discovery(monkeypatch, tmp_path):
    arm64 = _write_node_exe(tmp_path / "ARM64" / "nodejs", 0xAA64)
    x64 = _write_node_exe(tmp_path / "x64" / "nodejs", 0x8664)
    monkeypatch.setattr(
        local_webgpu_asr, "sys", SimpleNamespace(platform="win32", frozen=True)
    )
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "win-amd64")
    monkeypatch.delenv("STT_APP_NODE_PATH", raising=False)
    monkeypatch.setenv("PATH", str(arm64.parent))
    monkeypatch.setenv("PROGRAMFILES", str(arm64.parent.parent))
    monkeypatch.setenv("PROGRAMW6432", str(arm64.parent.parent))
    monkeypatch.setattr(local_webgpu_asr.shutil, "which", lambda name: str(arm64))
    return arm64, x64


@pytest.mark.parametrize("location", ["PATH", "PROGRAMW6432"])
def test_frozen_windows_runner_selects_x64_node(
    monkeypatch, tmp_path, windows_node_discovery, location
):
    arm64, x64 = windows_node_discovery
    if location == "PATH":
        monkeypatch.setenv(
            "PATH", os.pathsep.join([str(arm64.parent), str(x64.parent)])
        )
    else:
        monkeypatch.setenv(location, str(x64.parent.parent))

    command = _started_command(monkeypatch, tmp_path, node_path=None)

    assert Path(command[0]) == x64


@pytest.mark.parametrize("override", [False, True])
def test_frozen_windows_runner_reports_missing_x64_node_before_start(
    monkeypatch, windows_node_discovery, override
):
    arm64, x64 = windows_node_discovery
    if override:
        # A conflicting explicit choice takes precedence over automatic discovery.
        monkeypatch.setenv("STT_APP_NODE_PATH", f'"{arm64}"')
        monkeypatch.setenv("PROGRAMW6432", str(x64.parent.parent))

    def unexpected(*args, **kwargs):
        pytest.fail("A mismatched Node installation must be caught before model setup")

    monkeypatch.setattr(LocalOnnxWebGpuTranscriber, "_ensure_snapshot", unexpected)
    monkeypatch.setattr(local_webgpu_asr.subprocess, "Popen", unexpected)

    with pytest.raises(TranscriptionError, match=r"x64.*STT_APP_NODE_PATH"):
        LocalOnnxWebGpuTranscriber(model_size="granite-speech-5.0-2b").preload_model()


def test_frozen_windows_runner_honors_quoted_x64_override(
    monkeypatch, tmp_path, windows_node_discovery
):
    _, x64 = windows_node_discovery
    monkeypatch.setenv("STT_APP_NODE_PATH", f'"{x64}"')

    assert Path(_started_command(monkeypatch, tmp_path, node_path=None)[0]) == x64


def test_windows_source_runner_accepts_native_arm64_node(
    monkeypatch, tmp_path, windows_node_discovery
):
    arm64, _ = windows_node_discovery
    monkeypatch.setattr(local_webgpu_asr.sys, "frozen", False)

    assert Path(_started_command(monkeypatch, tmp_path, node_path=None)[0]) == arm64


def test_npm_is_taken_from_the_selected_node_installation(
    monkeypatch, windows_node_discovery
):
    arm64, x64 = windows_node_discovery
    npm = arm64.with_name("npm.cmd")
    npm.touch()
    monkeypatch.setattr(
        local_webgpu_asr.shutil, "which", lambda name: str(x64.with_name("npm.cmd"))
    )

    assert local_webgpu_asr._npm_executable(str(arm64)) == str(npm)


def _started_command(monkeypatch, tmp_path, *, node_path="node", **kwargs) -> list[str]:
    """The Node command line one `preload_model()` produces, with no real child."""
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    commands: list[list[str]] = []
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber, "_ensure_snapshot", lambda self: tmp_path
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_start_reader_threads",
        lambda self, process: None,
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_read_json_message",
        lambda self, state, deadline: {"ok": True, "device": "cpu"},
    )
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node, runner, **_kwargs: None,
    )
    monkeypatch.setattr(
        local_webgpu_asr.subprocess,
        "Popen",
        lambda command, **_kwargs: commands.append(list(command)) or _FakeProcess(),
    )
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="granite-speech-5.0-2b",
        node_path=node_path,
        runner_path=runner,
        **kwargs,
    )
    try:
        transcriber.preload_model()
    finally:
        transcriber.close()
    assert commands
    return commands[0]


def test_a_measured_device_is_passed_to_the_runner_as_prefer(monkeypatch, tmp_path):
    command = _started_command(monkeypatch, tmp_path, preferred_device="cpu")

    assert command[command.index("--prefer") + 1] == "cpu"
    # After --dtype, so everything the runner's argument parser saw before it
    # still arrives in exactly the order it always has.
    assert command.index("--prefer") == command.index("--dtype") + 2


def test_without_a_measurement_the_runner_command_is_unchanged(monkeypatch, tmp_path):
    """The user's running app starts Node children from this working tree, so a
    caller with nothing measured must produce exactly today's command line."""
    plain = _started_command(monkeypatch, tmp_path)
    pinned = _started_command(monkeypatch, tmp_path, device="cpu")

    assert "--prefer" not in plain
    assert "--prefer" not in pinned


def test_runner_receives_an_absolute_model_path(monkeypatch, tmp_path):
    snapshot = _write_required_snapshot(tmp_path, "granite-speech-5.0-2b")
    monkeypatch.chdir(tmp_path.parent)
    command = _started_command(monkeypatch, snapshot.relative_to(tmp_path.parent))

    assert Path(command[command.index("--model-path") + 1]) == snapshot


@pytest.mark.parametrize(
    ("device", "preferred", "expected"),
    [
        ("auto", "cpu", "cpu"),
        ("auto", " DML ", "dml"),
        # Already the first device `auto` tries: nothing to reorder.
        ("auto", "webgpu", ""),
        ("auto", "cuda", ""),
        ("auto", "", ""),
        ("auto", None, ""),
        # A pinned policy is the user's own decision and outranks a benchmark.
        ("cpu", "dml", ""),
        ("gpu", "cpu", ""),
        ("dml", "cpu", ""),
        ("webgpu", "cpu", ""),
    ],
)
def test_the_transcriber_keeps_only_a_preference_that_changes_something(
    device, preferred, expected
):
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="granite-speech-5.0-2b",
        device=device,
        preferred_device=preferred,
    )

    assert transcriber.preferred_device == expected


def test_cpu_measured_as_fastest_is_not_reported_as_a_failed_gpu(monkeypatch, tmp_path):
    """The old text says the GPU "was not available or did not load". With CPU
    measured as the fastest device for this model the runtime never tried a GPU
    at all, so that sentence would be false and its red warning misleading."""
    runner = tmp_path / "runner.mjs"
    runner.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber, "_ensure_snapshot", lambda self: tmp_path
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_start_reader_threads",
        lambda self, process: None,
    )
    monkeypatch.setattr(
        LocalOnnxWebGpuTranscriber,
        "_read_json_message",
        lambda self, state, deadline: {
            "ok": True,
            "device": "cpu",
            "gpuAvailable": False,
            "fallbackErrors": [],
        },
    )
    monkeypatch.setattr(
        local_webgpu_asr,
        "_ensure_js_runtime_available",
        lambda node, runner, **_kwargs: None,
    )
    monkeypatch.setattr(
        local_webgpu_asr.subprocess,
        "Popen",
        lambda command, **_kwargs: _FakeProcess(),
    )
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="granite-speech-5.0-2b",
        node_path="node",
        runner_path=runner,
        preferred_device="cpu",
    )
    progress: list[str] = []
    transcriber.set_progress_callback(progress.append)

    try:
        transcriber.preload_model()
    finally:
        transcriber.close()

    assert "benchmark" in transcriber.runtime_status_text()
    assert "did not load" not in transcriber.runtime_status_text()
    assert transcriber.runtime_warning == ""
    assert any("CPU first (fastest in your benchmark)" in line for line in progress)
    # And the child is not torn down and restarted after every transcription:
    # a CPU run that was chosen rather than fallen back to reports no fallback
    # details at all, which is what the restart rule already keys on.
    assert transcriber._should_restart_after_cpu_fallback() is False


def test_a_real_cpu_fallback_is_still_reported_as_one():
    """The measured-CPU wording must not swallow the case it was carved out of:
    `auto` with nothing measured that ends on CPU is still a failed GPU load."""
    transcriber = LocalOnnxWebGpuTranscriber(model_size="granite-speech-5.0-2b")
    transcriber._set_runtime_status("cpu", False, ["webgpu: no adapter"])

    assert "did not load" in transcriber.runtime_status_text()
    assert transcriber.runtime_warning
    assert transcriber._should_restart_after_cpu_fallback() is True


def test_a_gpu_measured_as_fastest_keeps_the_normal_status_text():
    """Only the CPU arm changes; a DirectML run says what it always said."""
    transcriber = LocalOnnxWebGpuTranscriber(
        model_size="granite-speech-5.0-2b", preferred_device="dml"
    )
    transcriber._set_runtime_status("dml", True, [])

    assert transcriber.runtime_status_text() == "ONNX runtime active on DirectML GPU."
    assert transcriber.runtime_warning == ""


def test_node_resolve_device_puts_a_measured_device_first():
    """The Python side only sends `--prefer`; the runner owns the real device
    list, so the reorder has to be proven in Node rather than modelled here."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed.")
    runner = (
        Path(local_webgpu_asr.__file__).resolve().parents[1] / "webgpu_asr_runner.mjs"
    )
    script = """
      import { pathToFileURL } from 'node:url';
      const runtime = await import(pathToFileURL(process.argv[1]).href);
      const call = (device, prefer, platform) =>
        runtime.resolveDevice(device, prefer, platform);
      const result = {
        win32Auto: call('auto', '', 'win32'),
        win32AutoCpu: call('auto', 'cpu', 'win32'),
        win32AutoDml: call('auto', 'dml', 'win32'),
        win32AutoUpper: call('auto', 'CPU', 'win32'),
        win32AutoWebgpu: call('auto', 'webgpu', 'win32'),
        win32AutoUnknown: call('auto', 'cuda', 'win32'),
        win32AutoMissing: runtime.resolveDevice('auto', undefined, 'win32'),
        win32AutoNoArgs: runtime.resolveDevice('auto'),
        linuxAuto: call('auto', '', 'linux'),
        linuxAutoCpu: call('auto', 'cpu', 'linux'),
        linuxAutoDml: call('auto', 'dml', 'linux'),
        win32Gpu: call('gpu', 'cpu', 'win32'),
        win32Cpu: call('cpu', 'dml', 'win32'),
        win32Dml: call('dml', 'cpu', 'win32'),
        win32Webgpu: call('webgpu', 'cpu', 'win32'),
      };
      console.log(JSON.stringify(result));
    """
    completed = subprocess.run(
        [node, "--input-type=module", "-e", script, str(runner)],
        check=True,
        capture_output=True,
        text=True,
        # A bound against a hang, not a speed claim -- see the WAV parser probe.
        timeout=60,
    )
    result = json.loads(completed.stdout)

    assert result["win32Auto"] == ["webgpu", "dml", "cpu"]
    assert result["win32AutoCpu"] == ["cpu", "webgpu", "dml"]
    assert result["win32AutoDml"] == ["dml", "webgpu", "cpu"]
    assert result["win32AutoUpper"] == ["cpu", "webgpu", "dml"]
    # Already first, unknown, absent: all leave the chain exactly as it was.
    assert result["win32AutoWebgpu"] == ["webgpu", "dml", "cpu"]
    assert result["win32AutoUnknown"] == ["webgpu", "dml", "cpu"]
    assert result["win32AutoMissing"] == ["webgpu", "dml", "cpu"]
    # An old Python caller passes one argument, and the user's running app
    # starts children from this same working tree, so that call must keep
    # answering what it always did. That call reads the real platform, and
    # DirectML exists on Windows only.
    assert result["win32AutoNoArgs"] == (
        ["webgpu", "dml", "cpu"] if sys.platform == "win32" else ["webgpu", "cpu"]
    )
    # DirectML is Windows-only, so a preference for it says nothing elsewhere.
    assert result["linuxAuto"] == ["webgpu", "cpu"]
    assert result["linuxAutoCpu"] == ["cpu", "webgpu"]
    assert result["linuxAutoDml"] == ["webgpu", "cpu"]
    # Every pinned policy ignores the preference.
    assert result["win32Gpu"] == ["webgpu", "dml"]
    assert result["win32Cpu"] == ["cpu"]
    assert result["win32Dml"] == ["dml"]
    assert result["win32Webgpu"] == ["webgpu"]


def test_the_granite_runner_sends_ibms_instruction_and_loads_the_published_dtypes():
    """Granite 5.0 2B answers German clips in English (WER 15.0 against 3.5)
    when it is given the 4.x instruction, and it loads from IBM's package only
    with the encoder in q4 and the embedding and decoder in q4f16. The runner
    is JavaScript that no Python test executes, so this pins its text."""
    runner = (
        Path(local_webgpu_asr.__file__).resolve().parents[1] / "webgpu_asr_runner.mjs"
    )
    source = runner.read_text(encoding="utf-8")

    assert (
        '"transcribe the speech with proper punctuation and capitalization."' in source
    )
    assert "The speech is in ${languageName}. Transcribe it exactly" in source
    assert 'embed_tokens: "q4f16"' in source
    assert 'decoder_model_merged: "q4f16"' in source
    assert "audio_encoder: dtype" in source
    assert 'new Set(["granite-speech-5.0-2b"])' in source


def test_exited_runner_still_delivers_its_final_stdout_line():
    transcriber = LocalOnnxWebGpuTranscriber(model_size="cohere-transcribe-2.0")
    process = _FakeProcess()

    class ExitAtPoll(queue.Queue):
        def get(self, *args, **kwargs):
            if process.returncode is None:
                process.returncode = 1
                self.put('{"retryLoad":true}')
                state.stdout_done.set()
                raise queue.Empty
            return super().get(*args, **kwargs)

    state = local_webgpu_asr._NodeProcessState(process, ExitAtPoll(), deque())
    assert transcriber._read_json_message(state, time.monotonic() + 1) == {
        "retryLoad": True
    }


@pytest.mark.parametrize("failure", ["inference_error", "crash"])
@pytest.mark.parametrize("source_change", ["unchanged", "replaced", "replaced_at_open"])
def test_native_wav_device_fallback_never_uses_replacement(
    monkeypatch, tmp_path, failure, source_change
):
    audio_path = tmp_path / "input.wav"
    replacement_path = tmp_path / "replacement.wav"
    fmt = _wav_fmt_base(1, 16)
    original = _wav_bytes(fmt, struct.pack("<h", 1000))
    replacement = _wav_bytes(fmt, struct.pack("<h", 2000))
    audio_path.write_bytes(original)
    replacement_path.write_bytes(replacement)
    # A same-size replacement can carry the original modified timestamp.
    original_stat = audio_path.stat()
    os.utime(
        replacement_path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns)
    )
    runner = tmp_path / "runner.mjs"
    runner.touch()
    transcriber = LocalOnnxWebGpuTranscriber(
        "cohere-transcribe-2.0-nano", node_path="node", runner_path=runner
    )
    reads = []

    def connect_runner(state):
        first = not state.prior_device_errors
        if first:
            state.stdout_queue.put(
                '{"type":"device-attempt","device":"webgpu","retryLoad":true}'
            )
        state.stdout_queue.put(
            json.dumps({"ok": True, "device": "webgpu" if first else "dml"})
        )

        class RequestPipe(io.StringIO):
            def write(self, line):
                count = super().write(line)
                request = json.loads(line)
                if request["command"] != "transcribe":
                    return count
                path = Path(request["audioPath"])
                if not first and source_change == "replaced_at_open":
                    replacement_path.replace(path)
                reads.append((path, path.read_bytes()))
                response = {"id": request["id"], "ok": True, "text": "transcript"}
                if first:
                    if source_change == "replaced":
                        replacement_path.replace(audio_path)
                    if failure == "crash":
                        state.process.returncode = 1
                        state.process.wait = lambda timeout=None: 1
                        state.stdout_done.set()
                        return count
                    response.update(
                        ok=False,
                        runtimeFailed=True,
                        retryLoad=True,
                        fallbackErrors=["webgpu: inference failed"],
                    )
                state.stdout_queue.put(json.dumps(response))
                return count

        state.process.stdin = RequestPipe()

    monkeypatch.setattr(transcriber, "_ensure_snapshot", lambda: tmp_path)
    monkeypatch.setattr(
        local_webgpu_asr, "_ensure_js_runtime_available", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        transcriber, "_spawn_runner", lambda *_args, **_kwargs: _FakeProcess()
    )
    monkeypatch.setattr(transcriber, "_start_reader_threads", connect_runner)

    try:
        if source_change != "unchanged":
            with pytest.raises(TranscriptionError, match="WAV file changed"):
                transcriber.transcribe_batch(audio_path)
            expected_reads = [(audio_path, original)]
            if source_change == "replaced_at_open":
                expected_reads.append((audio_path, replacement))
            assert reads == expected_reads
        else:
            assert transcriber.transcribe_batch(audio_path) == "transcript"
            assert reads == [(audio_path, original), (audio_path, original)]
    finally:
        transcriber.close()


@pytest.mark.parametrize("end", ["ready", "cancel", "timeout", "spawn"])
def test_fallback_holds_the_same_package_lease_until_the_last_runner_exits(
    monkeypatch, tmp_path, end
):
    runner = tmp_path / "runner.mjs"
    runner.touch()
    model = LocalOnnxWebGpuTranscriber(
        "cohere-transcribe-2.0-nano", node_path="node", runner_path=runner
    )
    clock = [0.0]
    leases = []
    starts = []
    releases = []

    def preflight(*args, **kwargs):
        lease = SimpleNamespace(release=lambda: releases.append(len(starts)))
        leases.append(lease)
        return lease

    def spawn(*_args, start_at):
        assert start_at == len(starts)
        if start_at and end == "spawn":
            raise OSError("child start refused")
        process = _FakeProcess()
        starts.append(process)
        return process

    def reply(_state, deadline):
        clock[0] += 2
        if len(starts) == 1:
            if end == "timeout":
                clock[0] = deadline + 1
            return {
                "ok": False,
                "fallbackErrors": ["webgpu: failed"],
                "retryLoad": True,
            }
        return {"ok": True, "device": "cpu"}

    monkeypatch.setattr(
        local_webgpu_asr, "time", SimpleNamespace(monotonic=lambda: clock[0])
    )
    monkeypatch.setattr(local_webgpu_asr, "_ensure_js_runtime_available", preflight)
    monkeypatch.setattr(model, "_ensure_snapshot", lambda: tmp_path)
    monkeypatch.setattr(model, "_spawn_runner", spawn)
    monkeypatch.setattr(model, "_start_reader_threads", lambda _state: None)
    monkeypatch.setattr(model, "_read_json_message", reply)
    model.set_cancel_check(lambda: end == "cancel" and bool(starts))
    try:
        if end == "ready":
            model.preload_model()
            assert model.runtime_start_ms_total == 4_000
            assert not releases
        else:
            error = {
                "cancel": TranscriptionCanceled,
                "timeout": TranscriptionError,
                "spawn": OSError,
            }[end]
            with pytest.raises(error):
                model.preload_model()
    finally:
        model.close()
    assert len(leases) == 1
    assert all(process.poll() is not None for process in starts)
    assert releases == [len(starts)]
