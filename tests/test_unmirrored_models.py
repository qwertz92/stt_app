"""Behaviour that only shows up on a network which blocks Hugging Face."""

from __future__ import annotations

import pytest

from stt_app.config import (
    FLUID_SPEECH_PRO_MODEL_SIZE,
    GRANITE_CTC_MODEL_SIZE,
    MODEL_REPO_MAP,
    MODELS_WITHOUT_MODELSCOPE_MIRROR,
    PARAKEET_MODEL_SIZE,
    PINNED_MODEL_FILES,
    modelscope_mirror_repos,
)
from stt_app.transcriber import local_webgpu_asr
from stt_app.transcriber.local_faster_whisper import format_model_download_error


@pytest.fixture(autouse=True)
def _no_real_modelscope(monkeypatch):
    """These tests switch the fallback on, so a lookup left unstubbed would
    reach the real sites (one did, and downloaded 1.73 GB): fail instead."""
    from stt_app.transcriber import modelscope_mirror as ms

    def refuse(url, *_args, **_kwargs):
        pytest.fail(f"a test reached the real ModelScope: {url}")

    monkeypatch.setattr(ms, "_open", refuse)


def _no_copy(*_args, **_kwargs):
    """Every ModelScope host answered, and none has a copy."""
    raise _no_copy_error()


def _no_copy_error():
    """What `install_verified_copy` raises when both hosts answered 404."""
    from stt_app.transcriber import modelscope_mirror as ms

    return ms.NoVerifiedCopy(
        [
            ms.CopyAttempt(host, "qwertz92/model", "missing", "HTTP 404")
            for host in ("modelscope.cn", "modelscope.ai")
        ]
    )


def test_unmirrored_models_are_named_not_guessed():
    """Every entry must be a model the app can actually offer."""
    for name in MODELS_WITHOUT_MODELSCOPE_MIRROR:
        assert name in MODEL_REPO_MAP, f"{name} is not a known model"


def test_the_unmirrored_set_is_exactly_what_was_verified():
    """Pin the set, so changing it cannot pass silently.

    Deriving the parametrization below from the set itself would keep every
    test green if an entry were dropped -- the models would quietly go back to
    "check your internet connection". The multilingual TurboCTC's owner copy
    on modelscope.ai is not uploaded yet (neither site had the repository on
    2026-12-08). Parakeet v3 and Fluid Speech Pro left the set on 2026-12-08,
    when their ModelScope copies were checked file by file against the pinned
    commits (`scripts/pinned_model_files.py --check --mirrors`).
    """
    assert frozenset({"granite-5.0-470m-turboctc-multi"}) == (
        MODELS_WITHOUT_MODELSCOPE_MIRROR
    )


@pytest.mark.parametrize("model_name", ["granite-5.0-470m-turboctc-multi"])
def test_unmirrored_download_error_does_not_blame_the_connection(model_name):
    """The old wording sent people to debug the one thing that was fine."""
    message = format_model_download_error(model_name, RuntimeError("hub is gone"))
    assert model_name in message
    assert "no ModelScope mirror" in message
    assert "internet connection" not in message
    # It must say what to do instead of only what broke.
    assert "Model Folder" in message or "unrestricted machine" in message


def test_mirrored_model_keeps_the_generic_error():
    message = format_model_download_error("small", RuntimeError("hub is gone"))
    assert "no ModelScope mirror" not in message
    assert "small" in message


def test_an_unmirrored_model_reports_the_missing_mirror(monkeypatch, tmp_path):
    """Regression test: this path used to end in the generic "check your
    internet connection" text, which is exactly wrong when the proxy denies
    the whole Generative-AI category and no mirror exists."""
    from stt_app.transcriber import modelscope_mirror as ms

    # ModelScope is reachable but holds no copy.
    monkeypatch.setattr(ms, "install_verified_copy", _no_copy)
    monkeypatch.setattr(ms, "modelscope_fallback_enabled", lambda: True)

    repo_id = MODEL_REPO_MAP[GRANITE_CTC_MODEL_SIZE]
    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr._download_onnx_via_modelscope(
            repo_id,
            tmp_path,
            ("*.onnx",),
            RuntimeError("hub unreachable"),
            GRANITE_CTC_MODEL_SIZE,
        )
    assert "no ModelScope mirror" in str(excinfo.value)


def test_mirrored_onnx_model_keeps_repo_oriented_error(monkeypatch, tmp_path):
    from stt_app.transcriber import modelscope_mirror as ms

    monkeypatch.setattr(ms, "repo_available", lambda *_a, **_k: False)
    monkeypatch.setattr(ms, "modelscope_fallback_enabled", lambda: True)

    repo_id = MODEL_REPO_MAP["cohere-transcribe-03-2026"]
    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr._download_onnx_via_modelscope(
            repo_id,
            tmp_path,
            ("*.onnx",),
            RuntimeError("hub unreachable"),
            "cohere-transcribe-03-2026",
        )
    assert "no ModelScope mirror" not in str(excinfo.value)
    assert repo_id in str(excinfo.value)


def test_download_is_not_called_finished_without_the_weights(tmp_path):
    """A metadata-only mirror must not pass as a completed download.

    ModelScope's copy of the cohere repo carries the JSON and the tokenizer but
    no ``onnx/`` directory. The transfer used to report success and the model
    then failed much later at load time with an error that said nothing about
    the download.
    """
    layout = local_webgpu_asr._MODEL_LAYOUTS["cohere-transcribe-03-2026"]
    # Everything the mirror does carry, and nothing it does not.
    for relative in (
        "config.json",
        "preprocessor_config.json",
        "processor_config.json",
        "tokenizer.json",
    ):
        (tmp_path / relative).write_text("{}", encoding="utf-8")

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr._verify_downloaded_layout(
            "cohere-transcribe-03-2026",
            MODEL_REPO_MAP["cohere-transcribe-03-2026"],
            tmp_path,
            layout,
        )
    message = str(excinfo.value)
    assert "downloaded incompletely" in message
    assert "onnx/encoder_model_q4.onnx" in message
    # It must point at the repo that came up short, not at the network.
    assert MODEL_REPO_MAP["cohere-transcribe-03-2026"] in message


def test_complete_download_passes_verification(tmp_path):
    layout = local_webgpu_asr._MODEL_LAYOUTS["cohere-transcribe-03-2026"]
    for relative in layout.required_files:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")

    local_webgpu_asr._verify_downloaded_layout(
        "cohere-transcribe-03-2026",
        MODEL_REPO_MAP["cohere-transcribe-03-2026"],
        tmp_path,
        layout,
    )


def test_missing_file_list_is_summarised_not_dumped(tmp_path):
    """An empty directory must not produce an unreadable wall of paths."""
    layout = local_webgpu_asr._MODEL_LAYOUTS["cohere-transcribe-03-2026"]
    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr._verify_downloaded_layout(
            "cohere-transcribe-03-2026",
            MODEL_REPO_MAP["cohere-transcribe-03-2026"],
            tmp_path,
            layout,
        )
    assert "more" in str(excinfo.value)


def test_public_download_path_reports_the_missing_mirror(monkeypatch, tmp_path):
    """Go through the real entry point, not the helper.

    Testing _download_onnx_via_modelscope directly still passes if the caller
    stops handing it the model name, which is exactly the wiring that turns a
    useful message back into "check your internet connection".
    """
    import huggingface_hub

    from stt_app.transcriber import modelscope_mirror as ms

    def blocked(*_args, **_kwargs):
        raise OSError("huggingface blocked by proxy")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", blocked)
    # ModelScope answers, but holds no copy of this repo.
    monkeypatch.setattr(ms, "modelscope_fallback_enabled", lambda: True)
    monkeypatch.setattr(ms, "install_verified_copy", _no_copy)
    monkeypatch.setattr(
        local_webgpu_asr,
        "webgpu_download_destination",
        lambda *_a, **_k: tmp_path / "dest",
    )

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(GRANITE_CTC_MODEL_SIZE)

    message = str(excinfo.value)
    assert "no ModelScope mirror" in message
    assert GRANITE_CTC_MODEL_SIZE in message
    assert "internet connection" not in message


@pytest.mark.parametrize(
    "model_name", [PARAKEET_MODEL_SIZE, FLUID_SPEECH_PRO_MODEL_SIZE]
)
def test_a_pinned_model_asks_for_a_verified_copy_of_its_commit(
    monkeypatch, tmp_path, model_name
):
    """The mirror serves a repository by name at whatever it holds now, so a
    pinned model never takes the plain "first host that has the repo" path:
    it asks for a copy whose files match the table, under every name that
    copy may carry."""
    import huggingface_hub

    from stt_app.transcriber import modelscope_mirror as ms

    hub_calls: list[dict] = []

    def blocked(*_args, **kwargs):
        hub_calls.append(kwargs)
        raise OSError("huggingface blocked by proxy")

    asked: list[tuple] = []

    def record(repo_ids, _dest, expected, **_kwargs):
        asked.append((repo_ids, expected))
        raise _no_copy_error()

    monkeypatch.setattr(huggingface_hub, "snapshot_download", blocked)
    monkeypatch.setattr(ms, "modelscope_fallback_enabled", lambda: True)
    monkeypatch.setattr(ms, "install_verified_copy", record)
    monkeypatch.setattr(
        ms, "find_repo", lambda *_a, **_k: pytest.fail("unverified lookup")
    )
    monkeypatch.setattr(
        local_webgpu_asr,
        "webgpu_download_destination",
        lambda *_a, **_k: tmp_path / "dest",
    )

    with pytest.raises(RuntimeError) as excinfo:
        local_webgpu_asr.download_webgpu_model_snapshot(model_name)

    pinned = PINNED_MODEL_FILES[model_name]
    assert hub_calls[0]["revision"] == pinned.revision
    assert asked == [(modelscope_mirror_repos(model_name), pinned.files)]
    assert asked[0][0][0] == MODEL_REPO_MAP[model_name]
    assert asked[0][0][-1].startswith("qwertz92/")
    message = str(excinfo.value)
    assert pinned.revision[:7] in message
    assert "internet connection" not in message


def test_public_download_path_keeps_the_repo_error_for_mirrored_models(
    monkeypatch, tmp_path
):
    """A mirrored model that fails for another reason must not be mislabelled.

    Both lookups are stubbed: with only `repo_available` patched, the pinned
    Granite 2B this test used once went through the hash-checked lookup to the
    real modelscope.cn and downloaded 1.73 GB into the test's folder."""
    import huggingface_hub

    from stt_app.transcriber import modelscope_mirror as ms

    def blocked(*_args, **_kwargs):
        raise OSError("huggingface blocked by proxy")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", blocked)
    monkeypatch.setattr(ms, "modelscope_fallback_enabled", lambda: True)
    monkeypatch.setattr(ms, "find_repo", lambda *_a, **_k: None)
    monkeypatch.setattr(ms, "install_verified_copy", _no_copy)
    monkeypatch.setattr(
        local_webgpu_asr,
        "webgpu_download_destination",
        lambda *_a, **_k: tmp_path / "dest",
    )

    for model_name in ("cohere-transcribe-03-2026", "granite-speech-5.0-2b"):
        with pytest.raises(RuntimeError) as excinfo:
            local_webgpu_asr.download_webgpu_model_snapshot(model_name)

        assert "no ModelScope mirror" not in str(excinfo.value)


def test_the_download_script_names_every_model_without_a_mirror():
    """Its module docstring is the `--help` epilog a user on a blocked network
    reads, and it still said "Three models" and listed three after a fourth had
    joined the set. `docs/models.md` has a table of its own."""
    import ast
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "download_model.py"
    docstring = ast.get_docstring(ast.parse(script.read_text(encoding="utf-8")))

    assert docstring is not None
    for model_name in sorted(MODELS_WITHOUT_MODELSCOPE_MIRROR):
        assert model_name in docstring, model_name
