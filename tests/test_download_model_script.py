"""The standalone download script must not delete another process's bytes."""

import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load_download_model():
    """Import the script as a real module.

    `runpy.run_path` returns a *copy* of the executed namespace, so
    patching that dict does not reach the functions' own globals and the
    real implementation runs regardless.
    """
    spec = importlib.util.spec_from_file_location(
        "_stt_download_model_script", _SCRIPTS / "download_model.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(_SCRIPTS))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(_SCRIPTS))
    return module


def test_cancelling_while_waiting_for_the_slot_deletes_nothing(monkeypatch):
    """Ctrl+C during the cross-process wait must leave partials alone.

    The wait exists because another process owns the cache directory, so
    the incomplete files in it are that process's resume point. Deleting
    them makes a multi-gigabyte download the app has queued restart from
    zero -- the same failure the coordinator's explicit-interest rule was
    written to prevent inside one process.
    """
    module = _load_download_model()
    download_model = module.download_model
    cleaned = []

    def _never_gets_the_slot(model_name, model_dir, download, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(module, "run_coordinated_download", _never_gets_the_slot)
    monkeypatch.setattr(
        module,
        "cleanup_incomplete_model_download",
        lambda *a, **k: cleaned.append(a) or (0, 0, 0),
    )

    with pytest.raises(SystemExit) as excinfo:
        download_model("large-v3", "D:/models")

    assert excinfo.value.code == 130
    assert cleaned == [], "cancelled while waiting, yet partial files were deleted"


def test_cancelling_our_own_download_still_cleans_up(monkeypatch):
    """The original behaviour must survive: our own partials are ours."""
    module = _load_download_model()
    download_model = module.download_model
    cleaned = []

    def _runs_then_interrupted(model_name, model_dir, download, **kwargs):
        download()

    def _download_interrupted(model_name, model_dir=""):
        raise KeyboardInterrupt

    monkeypatch.setattr(module, "run_coordinated_download", _runs_then_interrupted)
    monkeypatch.setattr(module, "download_model_snapshot", _download_interrupted)
    monkeypatch.setattr(
        module,
        "cleanup_incomplete_model_download",
        lambda *a, **k: cleaned.append(a) or (2, 4096, 0),
    )

    with pytest.raises(SystemExit) as excinfo:
        download_model("large-v3", "D:/models")

    assert excinfo.value.code == 130
    assert cleaned == [("large-v3", "D:/models")]


def test_cancel_cleans_only_the_destination_while_holding_the_slot(
    monkeypatch, tmp_path
):
    module = _load_download_model()
    from stt_app.transcriber import local_faster_whisper

    custom = tmp_path / "custom"
    default = tmp_path / "default"
    monkeypatch.setattr(
        local_faster_whisper, "default_hf_cache_dir", lambda: str(default)
    )
    destination = local_faster_whisper.download_destination_dir("large-v3", str(custom))
    own_partial = destination / "blobs" / "own.incomplete"
    foreign_partials = (
        default / destination.name / "foreign.incomplete",
        custom / "faster-whisper-large-v3" / "foreign.ms-part",
    )
    for path in (own_partial, *foreign_partials):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"partial")

    def coordinated_download(model_name, model_dir, callback):
        try:
            callback()
        finally:
            assert not own_partial.exists(), "cleanup raced the next lock owner"
            assert all(path.exists() for path in foreign_partials)

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(module, "run_coordinated_download", coordinated_download)
    monkeypatch.setattr(module, "download_model_snapshot", interrupted)

    with pytest.raises(SystemExit) as excinfo:
        module.download_model("large-v3", str(custom))
    assert excinfo.value.code == 130


def test_download_initializes_system_trust_and_ca_environment(monkeypatch, capsys):
    module = _load_download_model()
    calls = []

    def coordinated_download(model_name, model_dir, callback):
        callback()
        return True

    def download(*args, **kwargs):
        assert calls == ["trust store", "CA environment"]
        return "snapshot"

    monkeypatch.setattr(
        module,
        "inject_system_trust_store",
        lambda: calls.append("trust store"),
        raising=False,
    )
    monkeypatch.setattr(
        module,
        "sync_ca_bundle_env_vars",
        lambda: calls.append("CA environment"),
        raising=False,
    )
    monkeypatch.setattr(module, "run_coordinated_download", coordinated_download)
    monkeypatch.setattr(module, "download_model_snapshot", download)

    monkeypatch.setattr(sys, "argv", ["download_model.py", "--model", "large-v3"])
    module.main()

    assert "  -> snapshot" in capsys.readouterr().out


def test_a_partial_the_cleanup_could_not_remove_is_reported(monkeypatch, capsys):
    """The script has the same two counts as the Local tab's drain, and said
    "Removed 1 incomplete file" for a partial that was still on the disk."""
    module = _load_download_model()
    download_model = module.download_model

    def _runs_then_interrupted(model_name, model_dir, download, **kwargs):
        download()

    def _download_interrupted(model_name, model_dir=""):
        raise KeyboardInterrupt

    monkeypatch.setattr(module, "run_coordinated_download", _runs_then_interrupted)
    monkeypatch.setattr(module, "download_model_snapshot", _download_interrupted)
    monkeypatch.setattr(
        module, "cleanup_incomplete_model_download", lambda *a, **k: (1, 1000, 1)
    )

    with pytest.raises(SystemExit):
        download_model("large-v3", "D:/models")

    err = capsys.readouterr().err
    assert "Removed 1 incomplete file (0.0 MB)." in err
    assert "1 incomplete file could not be removed (still in use)." in err


def _certificate_failure() -> Exception:
    """A real chained certificate error, as huggingface_hub delivers it."""
    import ssl

    cert = ssl.SSLCertVerificationError(
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
        "unable to get local issuer certificate"
    )
    try:
        raise cert
    except Exception as exc:  # build a real chain on purpose
        return exc


@pytest.mark.parametrize(
    ("label", "message_template"),
    [
        (
            "mirrored ONNX model, Hugging Face refused",
            (
                "Model download for 'onnx-community/x' failed: {cause}. "
                "See docs/models.md."
            ),
        ),
        (
            "both sources failed",
            (
                "Model download for 'onnx-community/x' failed on Hugging Face "
                "({cause}) and on the ModelScope mirror (connection timed out)."
            ),
        ),
    ],
)
def test_a_certificate_failure_reaches_the_help_box_whatever_the_wording(
    monkeypatch, capsys, label, message_template
):
    """The guard must read the exception, not two hand-picked wordings.

    `format_model_download_error` has a mirrored and an unmirrored branch and
    the ONNX download path adds two more message shapes. Matching wordings
    meant one and the same corporate proxy produced the CA-bundle guidance and
    exit 2 for `--model large-v3` and a bare "Download failed" with exit 1 for a
    mirrored ONNX model, which is the asymmetry the box exists to remove.
    """
    module = _load_download_model()
    cause = _certificate_failure()
    wrapped = RuntimeError(message_template.format(cause=cause))
    wrapped.__cause__ = cause

    assert "SSL certificate verification failed" not in str(wrapped), label
    assert "looked like a certificate error" not in str(wrapped), label

    def _explode(*_args, **_kwargs):
        raise wrapped

    monkeypatch.setattr(module, "run_coordinated_download", _explode)

    with pytest.raises(SystemExit) as excinfo:
        module.download_model("large-v3", None)

    assert excinfo.value.code == 2, (
        f"{label}: a certificate failure exited {excinfo.value.code} instead "
        "of 2, so the user never saw the CA-bundle guidance"
    )
    assert "SSL CERTIFICATE ERROR" in capsys.readouterr().err


def test_the_help_box_does_not_claim_a_mirror_was_tried_when_there_is_none(capsys):
    """The note must match what the download did for the model.

    For a model in `MODELS_WITHOUT_MODELSCOPE_MIRROR` ModelScope is asked
    (a pinned model's hash-checked lookup runs whether or not a copy is known
    to exist) and has none, so neither "Hugging Face was the only source
    tried" nor "both sources were unreachable" is true. modelscope.ai is
    asked only for a hash-checked model, so the note for the others must not
    say every model asks both hosts.
    """
    module = _load_download_model()

    module._print_ssl_help("granite-5.0-470m-turboctc-multi")
    unmirrored = capsys.readouterr().err
    assert "no ModelScope copy" in unmirrored
    assert "only source tried" not in unmirrored
    assert "unreachable" not in unmirrored

    module._print_ssl_help("large-v3")
    mirrored = capsys.readouterr().err
    assert "ModelScope could not stand in either" in mirrored
    assert "then modelscope.ai" not in mirrored
    assert "modelscope.ai too for a model" in mirrored


def test_the_manual_download_step_does_not_send_onnx_models_to_the_wrong_guide(
    capsys,
):
    """`docs/models.md` says manual browser import is CTranslate2 only.

    Pointing an ONNX model's manual-download step at it offered a workaround
    that the referenced instructions refuse, and the default model is now the
    one most likely to reach this box.
    """
    module = _load_download_model()

    module._print_ssl_help("parakeet-tdt-0.6b-v3")
    onnx = capsys.readouterr().err.split("4. MANUAL BROWSER DOWNLOAD:")[1]
    assert "Model Folder" in onnx
    assert "for how to arrange the files" not in onnx

    module._print_ssl_help("large-v3")
    whisper = capsys.readouterr().err.split("4. MANUAL BROWSER DOWNLOAD:")[1]
    assert "for how to arrange the files" in whisper


def test_the_manual_steps_fetch_the_commit_a_pinned_model_is_pinned_to(capsys):
    """Fluid Speech Pro is downloaded at one commit, and the app's size estimate
    and measurements describe that commit. A clone or a browser download of
    the default branch can be other files under the same name, so the two
    manual workarounds must name the commit; an unpinned model keeps `main`
    and gets no checkout step."""
    module = _load_download_model()
    revision = "fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581"

    module._print_ssl_help("fluid-speech-pro")
    pinned = capsys.readouterr().err
    assert f"git -C fluid-speech-pro-onnx checkout {revision}" in pinned
    assert (
        "https://huggingface.co/FluidVoice-Labs/fluid-speech-pro-onnx/"
        f"tree/{revision}" in pinned
    )
    assert "/tree/main" not in pinned

    # Parakeet v3 is pinned too since 2026-12-08; Cohere is not.
    module._print_ssl_help("cohere-transcribe-03-2026")
    unpinned = capsys.readouterr().err
    assert "checkout" not in unpinned
    assert "onnx-community/cohere-transcribe-03-2026-ONNX/tree/main" in unpinned


def test_the_model_list_names_each_model_s_runtime_and_mode(capsys, monkeypatch):
    """Every offered model is listed with how it runs. The language column
    left with the last English-only model (`distil-large-v3.5`, retired
    2026-12-08): every offered model covers more than one language."""
    from stt_app.config import VALID_MODEL_SIZES

    module = _load_download_model()
    monkeypatch.setattr(sys, "argv", ["download_model.py", "--list"])

    module.main()

    lines = {
        line.split("->")[0].strip(): line
        for line in capsys.readouterr().out.splitlines()
        if "->" in line
    }
    assert set(lines) == set(VALID_MODEL_SIZES), lines
    assert "(CTranslate2, batch only)" in lines["large-v3-turbo"]
    assert "int8 ONNX, batch only" in lines["granite-5.0-470m-turboctc-multi"]
    assert "batch and true streaming" in lines["nemotron-3.5-asr-streaming-0.6b-int4"]
    assert not any("English only" in line for line in lines.values()), lines
