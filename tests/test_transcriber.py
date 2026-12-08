import ast
import io
import subprocess
import sys
import textwrap
import wave
from pathlib import Path

import pytest

from stt_app.config import NEVER_DOWNLOAD_LABEL
from stt_app.transcriber import local_faster_whisper
from stt_app.transcriber.base import TranscriptionCanceled, TranscriptionError
from stt_app.transcriber.local_faster_whisper import LocalFasterWhisperTranscriber


class Segment:
    def __init__(self, text):
        self.text = text


class FakeModel:
    def __init__(self):
        self.calls = []
        self.next_text = "hello world"

    def transcribe(
        self, audio_source, language=None, vad_filter=True, initial_prompt=None
    ):
        self.calls.append(
            {
                "audio_source": audio_source,
                "language": language,
                "vad_filter": vad_filter,
                "initial_prompt": initial_prompt,
            }
        )
        words = self.next_text.split(" ")
        return [Segment(word) for word in words], {"language": "en"}


class ExplodingModel:
    def transcribe(
        self, audio_source, language=None, vad_filter=True, initial_prompt=None
    ):
        raise RuntimeError("model failed")


class MissingDependencyModel:
    def transcribe(
        self, audio_source, language=None, vad_filter=True, initial_prompt=None
    ):
        exc = ModuleNotFoundError("No module named 'requests'")
        exc.name = "requests"
        raise exc


def _build_wav_bytes(sample_rate=16000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(b"\x00\x00" * 160)
    return buffer.getvalue()


def test_local_transcriber_transcribe_batch_from_bytes():
    model = FakeModel()
    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=lambda *args, **kwargs: model,
    )

    text = transcriber.transcribe_batch(_build_wav_bytes())

    assert text == "hello world"
    assert len(model.calls) == 1
    assert model.calls[0]["language"] is None


class _GeneratorModel:
    """Yields segments lazily so a cancel can stop decoding between segments."""

    def __init__(self):
        self.yielded = []

    def transcribe(
        self, audio_source, language=None, vad_filter=True, initial_prompt=None
    ):
        def gen():
            for word in ("one", "two", "three"):
                self.yielded.append(word)
                yield Segment(word)

        return gen(), {"language": "en"}


def test_transcribe_batch_aborts_between_segments_on_cancel():
    model = _GeneratorModel()
    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=lambda *args, **kwargs: model,
    )

    # Keyed on decoding progress, not on a call count, so the cancel lands
    # between segments wherever the earlier checks happen to fall. Note this
    # test therefore says nothing about the check *before* the model load --
    # `test_a_cancel_before_the_run_does_not_load_the_model` covers that, and
    # keying this one on progress is exactly what stopped it covering both.
    def cancel_check():
        return bool(model.yielded)

    transcriber.set_cancel_check(cancel_check)

    with pytest.raises(TranscriptionCanceled):
        transcriber.transcribe_batch(_build_wav_bytes())

    # Stopped early: it did not consume all three segments.
    assert model.yielded == ["one"]


def test_a_cancel_before_the_run_does_not_load_the_model():
    """The check has to sit above `_ensure_model`, not only above the decode.

    A job cancelled while it waited in the single-worker queue would otherwise
    still pull a multi-gigabyte model into memory to throw the result away --
    and, worse, hold the shared runtime lease while doing it. Keying the
    between-segments test on decoding progress left this uncovered: deleting
    the pre-load check passes every other test in the suite.
    """
    loaded: list[str] = []

    def _factory(*_args, **_kwargs):
        loaded.append("model")
        return FakeModel()

    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=_factory,
    )
    transcriber.set_cancel_check(lambda: True)

    with pytest.raises(TranscriptionCanceled):
        transcriber.transcribe_batch(_build_wav_bytes())

    assert loaded == [], (
        "the model was loaded for a job that had already been cancelled"
    )


def test_transcribe_batch_completes_when_cancel_check_stays_false():
    model = FakeModel()
    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=lambda *args, **kwargs: model,
    )
    transcriber.set_cancel_check(lambda: False)

    assert transcriber.transcribe_batch(_build_wav_bytes()) == "hello world"


def test_local_transcriber_sets_language_when_explicit():
    model = FakeModel()
    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="de",
        model_factory=lambda *args, **kwargs: model,
    )

    transcriber.transcribe_batch(_build_wav_bytes())

    assert model.calls[0]["language"] == "de"


def test_local_transcriber_rejects_non_whisper_language_hint():
    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="ast",
    )

    assert transcriber._language_arg() is None


def test_local_transcriber_wraps_model_errors():
    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=lambda *args, **kwargs: ExplodingModel(),
    )

    with pytest.raises(TranscriptionError):
        transcriber.transcribe_batch(_build_wav_bytes())


def test_local_transcriber_missing_dependency_message_contains_fix_hint():
    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=lambda *args, **kwargs: MissingDependencyModel(),
    )

    with pytest.raises(TranscriptionError) as error:
        transcriber.transcribe_batch(_build_wav_bytes())

    message = str(error.value)
    assert "requests" in message
    assert "uv sync --group dev" in message


def test_local_transcriber_reuses_model_instance_between_calls():
    model = FakeModel()
    create_calls = {"count": 0}

    def factory(*args, **kwargs):
        create_calls["count"] += 1
        return model

    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=factory,
    )

    transcriber.transcribe_batch(_build_wav_bytes())
    transcriber.transcribe_batch(_build_wav_bytes())

    assert create_calls["count"] == 1


class HubOfflineModel:
    def transcribe(
        self, audio_source, language=None, vad_filter=True, initial_prompt=None
    ):
        raise OSError(
            "An error happened while trying to locate the files on the Hub "
            "and we cannot find the appropriate snapshot folder for the "
            "specified revision on the local disk. Please check your internet "
            "connection and try again."
        )


def test_local_transcriber_hub_offline_message_is_actionable():
    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=lambda *args, **kwargs: HubOfflineModel(),
    )

    with pytest.raises(TranscriptionError) as error:
        transcriber.transcribe_batch(_build_wav_bytes())

    message = str(error.value)
    assert "not cached locally" in message
    assert NEVER_DOWNLOAD_LABEL in message
    assert "restricted" in message.lower()


def test_offline_mode_passes_local_files_only():
    """offline_mode=True must pass local_files_only=True to WhisperModel."""
    captured_kwargs = {}

    def capturing_factory(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return FakeModel()

    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=capturing_factory,
        offline_mode=True,
    )
    transcriber.transcribe_batch(_build_wav_bytes())

    assert captured_kwargs.get("local_files_only") is True


def test_model_dir_passes_download_root():
    """model_dir must be forwarded as download_root to WhisperModel."""
    captured_kwargs = {}

    def capturing_factory(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return FakeModel()

    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=capturing_factory,
        model_dir="/tmp/my-models",
    )
    transcriber.transcribe_batch(_build_wav_bytes())

    assert captured_kwargs.get("download_root") == "/tmp/my-models"


def test_default_model_dir_omits_download_root():
    """When model_dir is empty, download_root should not be passed."""
    captured_kwargs = {}

    def capturing_factory(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return FakeModel()

    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=capturing_factory,
        model_dir="",
    )
    transcriber.transcribe_batch(_build_wav_bytes())

    assert "download_root" not in captured_kwargs


def _write_whisper_snapshot(cache, revision, *, complete=True):
    root = local_faster_whisper.download_destination_dir("large-v3", str(cache))
    snapshot = root / "snapshots" / revision
    snapshot.mkdir(parents=True)
    for name in (
        "config.json",
        "model.bin",
        "vocabulary.txt",
        "preprocessor_config.json",
    ):
        (snapshot / name).write_bytes(b"fixture")
    if complete:
        (snapshot / "tokenizer.json").write_bytes(b"fixture")
    return snapshot


@pytest.mark.parametrize(
    ("offline", "current_complete"), [(False, True), (True, False)]
)
def test_whisper_opens_the_resolved_complete_snapshot(
    monkeypatch, tmp_path, real_model_prefetch, offline, current_complete
):
    old = _write_whisper_snapshot(tmp_path, "aaaaa")
    current = _write_whisper_snapshot(tmp_path, "bbbbb", complete=current_complete)
    ref = current.parent.parent / "refs" / "main"
    ref.parent.mkdir()
    ref.write_text(current.name + "\n", encoding="utf-8")
    calls = []

    def factory(path, **kwargs):
        calls.append((path, kwargs))
        return object()

    def unexpected_download(*args, **kwargs):
        pytest.fail("a complete snapshot is already cached")

    monkeypatch.setattr(local_faster_whisper, "_default_model_factory", factory)
    monkeypatch.setattr(
        local_faster_whisper.local_runtime_support, "unavailable_reason", lambda _: None
    )
    monkeypatch.setattr(
        "stt_app.model_download_coordinator.run_coordinated_download",
        unexpected_download,
    )
    LocalFasterWhisperTranscriber(
        model_size="large-v3", model_dir=str(tmp_path), offline_mode=offline
    ).preload_model()

    path, kwargs = calls[0]
    assert Path(path) == (current if current_complete else old)
    assert kwargs["local_files_only"] is True


def test_whisper_rechecks_the_snapshot_after_the_download(
    monkeypatch, tmp_path, real_model_prefetch
):
    def unexpected_factory(*args, **kwargs):
        pytest.fail("WhisperModel would run its own download")

    def incomplete_download(*args, **kwargs):
        _write_whisper_snapshot(tmp_path, "downloaded", complete=False)
        return True

    monkeypatch.setattr(
        local_faster_whisper, "_default_model_factory", unexpected_factory
    )
    monkeypatch.setattr(
        local_faster_whisper.local_runtime_support, "unavailable_reason", lambda _: None
    )
    monkeypatch.setattr(
        "stt_app.model_download_coordinator.run_coordinated_download",
        incomplete_download,
    )
    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3", model_dir=str(tmp_path)
    )

    with pytest.raises(TranscriptionError, match="no complete"):
        transcriber.preload_model()


def test_custom_vocabulary_passes_initial_prompt_to_batch_transcribe():
    model = FakeModel()
    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=lambda *args, **kwargs: model,
        custom_vocabulary="Kubernetes, Splunk SOAR",
    )

    transcriber.transcribe_batch(_build_wav_bytes())

    assert model.calls[0]["initial_prompt"] == "Kubernetes, Splunk SOAR"


def test_empty_custom_vocabulary_omits_initial_prompt():
    model = FakeModel()
    transcriber = LocalFasterWhisperTranscriber(
        model_size="large-v3",
        language_mode="auto",
        model_factory=lambda *args, **kwargs: model,
        custom_vocabulary="",
    )

    transcriber.transcribe_batch(_build_wav_bytes())

    assert model.calls[0]["initial_prompt"] is None


def test_importing_one_transcriber_does_not_pull_in_every_provider_sdk():
    """`stt_app.transcriber` resolves its names lazily (PEP 562).

    Importing any submodule runs the package first. While the package imported
    every provider eagerly, the two worker subprocesses -- which only ever scan
    a directory or download a file -- each paid for the AssemblyAI, Deepgram,
    OpenAI, Groq, ElevenLabs, Azure and Fun-ASR modules at every launch.
    """
    probe = textwrap.dedent(
        r"""
        import sys
        import stt_app.transcriber.local_faster_whisper  # noqa: F401
        loaded = sorted(
            name
            for name in sys.modules
            if name.startswith("stt_app.transcriber.")
        )
        print("\n".join(loaded))
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    loaded = set(result.stdout.split())
    providers = {
        "stt_app.transcriber.assemblyai_provider",
        "stt_app.transcriber.azure_provider",
        "stt_app.transcriber.custom_endpoint_provider",
        "stt_app.transcriber.deepgram_provider",
        "stt_app.transcriber.elevenlabs_provider",
        "stt_app.transcriber.factory",
        "stt_app.transcriber.funasr_provider",
        "stt_app.transcriber.groq_provider",
        "stt_app.transcriber.openai_provider",
    }
    assert loaded & providers == set(), (
        f"importing one local transcriber dragged in {sorted(loaded & providers)}"
    )
    assert "stt_app.transcriber.local_faster_whisper" in loaded


# The package's public surface, spelled out so a name cannot be dropped by
# editing the lazy map alone -- `__all__` is derived from that map, so a
# deletion there would silently shrink the API without failing anything.
_TRANSCRIBER_PACKAGE_EXPORTS = {
    "AssemblyAITranscriber",
    "AzureLlmSpeechTranscriber",
    "CustomEndpointTranscriber",
    "DeepgramTranscriber",
    "ElevenLabsTranscriber",
    "FunAsrTranscriber",
    "GeminiTranscriber",
    "GroqTranscriber",
    "ITranscriber",
    "LocalFasterWhisperTranscriber",
    "MetaTranscriber",
    "MistralTranscriber",
    "OpenAITranscriber",
    "OpenRouterTranscriber",
    "SonioxTranscriber",
    "SpeechmaticsTranscriber",
    "TranscriptionError",
    "create_transcriber",
    "find_cached_models",
}


def test_every_exported_transcriber_name_still_resolves():
    """The lazy map must stay in step with what the package promises."""
    import stt_app.transcriber as package

    assert set(package.__all__) == _TRANSCRIBER_PACKAGE_EXPORTS
    for name in package.__all__:
        assert getattr(package, name) is not None, name
    missing = "ThisNameDoesNotExist"
    with pytest.raises(AttributeError):
        getattr(package, missing)


def test_the_typed_imports_and_the_lazy_map_name_the_same_modules():
    """A name typed for static checkers but absent from the map is an
    ``AttributeError`` at runtime that no type checker can see, and the
    reverse hides the name from every editor and linter."""
    import stt_app.transcriber as package

    source = Path(package.__file__).read_text(encoding="utf-8")
    typed: dict[str, str] = {}
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.If):
            continue
        if not (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING"):
            continue
        for statement in ast.walk(node):
            if isinstance(statement, ast.ImportFrom):
                module = "." * statement.level + (statement.module or "")
                for alias in statement.names:
                    typed[alias.asname or alias.name] = module

    assert typed == package._LAZY_ATTRIBUTES, (
        "the TYPE_CHECKING imports and the lazy map disagree: "
        f"typed-only={sorted(set(typed) - set(package._LAZY_ATTRIBUTES))}, "
        f"lazy-only={sorted(set(package._LAZY_ATTRIBUTES) - set(typed))}"
    )
