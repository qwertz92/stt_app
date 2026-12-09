"""Tests for transcriber factory — all engine branches."""

from __future__ import annotations

from dataclasses import replace

import pytest
from _rest_fakes import wav_seconds

from stt_app.config import (
    DEFAULT_ENGINE,
    DEFAULT_MODEL_SIZE,
    LOCAL_ONNX_MODEL_SIZES,
    VALID_ENGINES,
    language_modes_for_selection,
    nemotron_provider_order,
)
from stt_app.settings_store import AppSettings
from stt_app.transcriber.assemblyai_provider import AssemblyAITranscriber
from stt_app.transcriber.azure_provider import AzureLlmSpeechTranscriber
from stt_app.transcriber.base import TranscriptionError
from stt_app.transcriber.deepgram_provider import DeepgramTranscriber
from stt_app.transcriber.factory import create_transcriber
from stt_app.transcriber.local_faster_whisper import LocalFasterWhisperTranscriber
from stt_app.transcriber.local_granite_ctc import LocalGraniteCtcTranscriber
from stt_app.transcriber.local_nemotron import LocalNemotronTranscriber
from stt_app.transcriber.local_webgpu_asr import LocalOnnxWebGpuTranscriber
from stt_app.transcriber.openai_provider import OpenAITranscriber


@pytest.mark.parametrize("auto_stop", [False, True])
def test_factory_local_returns_local_transcriber(auto_stop):
    # Explicit: the default local model is not a faster-whisper size, so
    # `AppSettings(engine="local")` alone no longer describes faster-whisper.
    settings = AppSettings(
        engine="local",
        model_size="small",
        vad_enabled=auto_stop,
        model_speech_detection_enabled=not auto_stop,
    )
    t = create_transcriber(settings)
    assert isinstance(t, LocalFasterWhisperTranscriber)
    assert t.vad_filter is not auto_stop


def test_factory_local_webgpu_model_returns_onnx_webgpu_transcriber():
    settings = AppSettings(engine="local", model_size="cohere-transcribe-03-2026")
    t = create_transcriber(settings)
    assert isinstance(t, LocalOnnxWebGpuTranscriber)


@pytest.mark.parametrize("auto_stop", [False, True])
def test_factory_local_nemotron_model_returns_nemotron_transcriber(auto_stop):
    settings = AppSettings(
        engine="local",
        model_size="nemotron-3.5-asr-streaming-0.6b-int4",
        vad_enabled=auto_stop,
        model_speech_detection_enabled=not auto_stop,
    )

    transcriber = create_transcriber(settings)

    assert isinstance(transcriber, LocalNemotronTranscriber)
    assert transcriber.use_runtime_vad is not auto_stop


def test_factory_assemblyai_returns_assemblyai_transcriber():
    settings = AppSettings(engine="assemblyai", assemblyai_model="universal-2")

    class FakeSecretStore:
        def get_api_key(self, name):
            return "test-key"

    t = create_transcriber(settings, secret_store=FakeSecretStore())
    assert isinstance(t, AssemblyAITranscriber)
    assert t._model == "universal-2"


def test_factory_openai_returns_openai_transcriber():
    settings = AppSettings(engine="openai")

    class FakeSecretStore:
        def get_api_key(self, name):
            return "openai-test-key"

    t = create_transcriber(settings, secret_store=FakeSecretStore())
    assert isinstance(t, OpenAITranscriber)


def test_factory_azure_returns_azure_transcriber():
    settings = AppSettings(
        engine="azure",
        azure_speech_model="mai-transcribe-2.5",
        azure_endpoint="https://my-res.cognitiveservices.azure.com",
    )

    class FakeSecretStore:
        def get_api_key(self, name):
            return "azure-test-key" if name == "azure" else None

    t = create_transcriber(settings, secret_store=FakeSecretStore())
    assert isinstance(t, AzureLlmSpeechTranscriber)
    assert t._model == "mai-transcribe-2.5"


def test_factory_deepgram_returns_deepgram_transcriber():
    settings = AppSettings(engine="deepgram", deepgram_model="nova-3")

    class FakeSecretStore:
        def get_api_key(self, name):
            return "test-key"

    t = create_transcriber(settings, secret_store=FakeSecretStore())
    assert isinstance(t, DeepgramTranscriber)
    assert t._model == "nova-3"


def test_factory_unknown_engine_falls_back_to_local():
    settings = AppSettings(engine="unknown_provider_xyz", model_size="small")
    t = create_transcriber(settings)
    assert isinstance(t, LocalFasterWhisperTranscriber)


def test_factory_unknown_engine_falls_back_to_the_default_local_model():
    """The fallback must follow `DEFAULT_MODEL_SIZE`, not stay on Whisper.

    `_create_local_transcriber` dispatches on `model_size`, so an unrecognised
    engine with the default model has to build the same runtime a fresh
    install does.
    """
    settings = AppSettings(engine="unknown_provider_xyz")

    assert settings.model_size == DEFAULT_MODEL_SIZE
    assert isinstance(create_transcriber(settings), LocalGraniteCtcTranscriber)


def test_factory_unknown_engine_with_webgpu_model_preserves_webgpu_runtime():
    settings = AppSettings(
        engine="unknown_provider_xyz",
        model_size="granite-speech-5.0-2b",
    )
    t = create_transcriber(settings)
    assert isinstance(t, LocalOnnxWebGpuTranscriber)


def test_factory_unknown_engine_with_nemotron_preserves_nemotron_runtime():
    settings = AppSettings(
        engine="unknown_provider_xyz",
        model_size="nemotron-3.5-asr-streaming-0.6b-int4",
    )

    transcriber = create_transcriber(settings)

    assert isinstance(transcriber, LocalNemotronTranscriber)


def test_every_engine_can_change_its_language_without_being_recreated():
    """The transcriber cache applies the language instead of rebuilding.

    The controller deliberately keeps ``language_mode`` out of its cache key so
    a language switch never reloads a local model. That only holds if every
    engine really accepts a language change on a live instance.
    """

    class FakeSecretStore:
        def get_api_key(self, name):
            return "test-key"

    for engine in VALID_ENGINES:
        settings = AppSettings(
            engine=engine,
            language_mode="auto",
            # Azure refuses to build without a resource endpoint.
            azure_endpoint="https://example.cognitiveservices.azure.com",
            # So does the custom endpoint without a base URL.
            custom_endpoint="https://llm-gateway.example.com/v1",
        )
        transcriber = create_transcriber(settings, secret_store=FakeSecretStore())

        assert callable(getattr(transcriber, "set_language_mode", None)), engine

        supported = language_modes_for_selection(
            engine,
            settings.model_size,
            settings.mode,
        )
        target = "de" if "de" in supported else supported[-1]
        transcriber.set_language_mode(target)

        assert transcriber._language_mode == target, engine


def test_every_local_runtime_can_change_its_language_without_being_recreated():
    """Same guard as above for the local runtimes, which are the expensive ones.

    Reloading a local model for a language switch costs seconds and gigabytes,
    which is exactly why the controller applies the language to the live
    instance instead of rebuilding it.
    """
    for model_size in (*LOCAL_ONNX_MODEL_SIZES, "small"):
        settings = AppSettings(engine="local", model_size=model_size)
        transcriber = create_transcriber(settings)

        supported = language_modes_for_selection("local", model_size, settings.mode)
        target = "de" if "de" in supported else supported[-1]
        transcriber.set_language_mode(target)

        assert transcriber._language_mode == target, model_size


def test_local_onnx_device_setting_reaches_the_transcriber():
    """The device is baked into the loaded runtime, so the setting has to reach
    the transcriber; the Benchmark tab could already pin a device but daily
    dictation always ran on `auto`."""
    base = AppSettings(engine="local", model_size="granite-speech-5.0-2b")

    for device in ("auto", "cpu", "webgpu", "dml", "gpu"):
        transcriber = create_transcriber(replace(base, local_onnx_device=device))
        assert transcriber.device == device


def test_device_policy_reaches_nemotron_as_a_provider_order():
    """Nemotron is offered in the ONNX Device picker, so the choice must reach
    it. ORT GenAI has DirectML and CPU only, so every GPU policy means DML."""
    base = AppSettings(
        engine="local", model_size="nemotron-3.5-asr-streaming-0.6b-int4"
    )
    expected = {
        "auto": ("dml", "cpu"),
        "gpu": ("dml",),
        "dml": ("dml",),
        "webgpu": ("dml",),
        "cpu": ("cpu",),
    }
    for device, providers in expected.items():
        transcriber = create_transcriber(replace(base, local_onnx_device=device))
        assert transcriber.provider_order == providers, device


def test_a_measured_device_reaches_the_node_runtime_as_a_preference():
    """`auto` has to start with the device a benchmark measured as fastest
    for this model; without this the setting reached nothing and the runner
    kept its own WebGPU-first order."""
    base = AppSettings(engine="local", model_size="granite-speech-5.0-2b")

    measured = create_transcriber(
        replace(
            base,
            onnx_auto_preferred_devices={"granite-speech-5.0-2b": "cpu"},
        )
    )
    assert measured.preferred_device == "cpu"

    # Nothing measured, and a measurement for another model, both leave the
    # normal chain alone.
    assert create_transcriber(base).preferred_device == ""
    other_model = create_transcriber(
        replace(
            base,
            onnx_auto_preferred_devices={"cohere-transcribe-03-2026": "cpu"},
        )
    )
    assert other_model.preferred_device == ""


def test_a_pinned_device_ignores_the_measurement_on_both_runtimes():
    """An explicit choice always wins; only `auto` consults the benchmark."""
    node_base = AppSettings(
        engine="local",
        model_size="granite-speech-5.0-2b",
        onnx_auto_preferred_devices={"granite-speech-5.0-2b": "cpu"},
    )
    nemotron_base = AppSettings(
        engine="local",
        model_size="nemotron-3.5-asr-streaming-0.6b-int4",
        onnx_auto_preferred_devices={"nemotron-3.5-asr-streaming-0.6b-int4": "cpu"},
    )

    for device in ("gpu", "webgpu", "dml", "cpu"):
        node = create_transcriber(replace(node_base, local_onnx_device=device))
        assert node.preferred_device == "", device
        nemotron = create_transcriber(replace(nemotron_base, local_onnx_device=device))
        assert nemotron.provider_order == nemotron_provider_order(device), device


def test_a_measured_device_reorders_nemotrons_provider_order():
    """ORT GenAI has DirectML and CPU only, so the one thing a measurement can
    say here is that CPU beat DirectML on this machine."""
    base = AppSettings(
        engine="local", model_size="nemotron-3.5-asr-streaming-0.6b-int4"
    )

    measured = create_transcriber(
        replace(
            base,
            onnx_auto_preferred_devices={"nemotron-3.5-asr-streaming-0.6b-int4": "cpu"},
        )
    )

    assert measured.provider_order == ("cpu", "dml")
    assert create_transcriber(base).provider_order == ("dml", "cpu")


def test_a_measured_device_never_reaches_a_runtime_that_has_no_device():
    """faster-whisper, onnx-asr and the Granite CTC graph take no device
    argument at all, so a stored entry for them (only a hand-edited file can
    produce one) must not appear as a constructor argument."""
    for model_size in (
        "small",
        "parakeet-tdt-0.6b-v3",
        "granite-5.0-470m-turboctc-multi",
    ):
        settings = AppSettings(
            engine="local",
            model_size=model_size,
            onnx_auto_preferred_devices={model_size: "cpu"},
        )

        transcriber = create_transcriber(settings)

        assert not hasattr(transcriber, "preferred_device"), model_size
        assert not hasattr(transcriber, "provider_order"), model_size


@pytest.mark.parametrize(
    "engine", [engine for engine in VALID_ENGINES if engine != DEFAULT_ENGINE]
)
def test_a_missing_key_points_at_the_providers_tab(engine):
    """The tab was renamed from Remote to API Keys on 2026-09-20 and to
    Providers on 2026-10-03.

    At the first rename four of the seven messages followed; AssemblyAI,
    Deepgram and Groq wrote the arrow as a character rather than as "->", so
    the search that renamed the others never matched them and they kept
    naming a place the tab bar no longer shows.
    """
    settings = AppSettings(
        engine=engine,
        azure_endpoint="https://example.cognitiveservices.azure.com",
        custom_endpoint="https://llm-gateway.example.com/v1",
    )
    with pytest.raises(TranscriptionError) as raised:
        create_transcriber(settings, secret_store=None)
    message = str(raised.value)
    assert "key is missing" in message
    assert message.endswith("Enter your key in Settings -> Providers.")


@pytest.mark.parametrize(
    "engine",
    [
        "openai",
        "groq",
        "azure",
        "custom",
        "speechmatics",
        "mistral",
        "meta",
        "openrouter",
        "soniox",
        "gemini",
    ],
)
def test_a_splitting_engine_judges_empty_parts_by_the_configured_threshold(
    monkeypatch, engine
):
    """A part of a long recording that came back empty is silent or a gap
    depending on the silence gate's threshold as the user set it -- the
    default would call a noisy room's tone a gap the user must listen to."""
    import importlib

    module = importlib.import_module(
        {
            "openai": "stt_app.transcriber.openai_provider",
            "groq": "stt_app.transcriber.groq_provider",
            "azure": "stt_app.transcriber.azure_provider",
            "custom": "stt_app.transcriber.custom_endpoint_provider",
            "speechmatics": "stt_app.transcriber.speechmatics_provider",
            "mistral": "stt_app.transcriber.mistral_provider",
            "meta": "stt_app.transcriber.meta_provider",
            "soniox": "stt_app.transcriber.soniox_provider",
            "gemini": "stt_app.transcriber.gemini_provider",
            # The same request code as the custom endpoint (a subclass).
            "openrouter": "stt_app.transcriber.custom_endpoint_provider",
        }[engine]
    )
    seen: list[float] = []

    def fake_parts(audio, request, *, silence_threshold, **_kwargs):
        seen.append(silence_threshold)
        return "ok"

    monkeypatch.setattr(module, "transcribe_in_parts", fake_parts)

    class FakeSecretStore:
        def get_api_key(self, provider):
            return "test-key"

    settings = AppSettings(
        engine=engine,
        silence_gate_threshold=0.02,
        azure_endpoint="https://my-res.cognitiveservices.azure.com",
        custom_endpoint="http://localhost:8000/v1",
        custom_model="whisper-1",
    )
    transcriber = create_transcriber(settings, secret_store=FakeSecretStore())

    # A real recording: Gemini decodes anything but the app's own format
    # before splitting, and would refuse a bare header ahead of the splitter.
    assert transcriber.transcribe_batch(wav_seconds(1.0)) == "ok"
    assert seen == [0.02]


class _AnyKeyStore:
    def get_api_key(self, name):
        return "test-key"


@pytest.mark.parametrize("region", ["auto", "us", "eu"])
def test_the_data_residency_region_reaches_assemblyai(region):
    """The setting is only useful if the factory hands it to the provider."""
    assemblyai = create_transcriber(
        AppSettings(engine="assemblyai", assemblyai_region=region),
        secret_store=_AnyKeyStore(),
    )
    assert assemblyai._region == region


@pytest.mark.parametrize(
    ("region", "host"), [("global", "api.deepgram.com"), ("eu", "api.eu.deepgram.com")]
)
def test_the_data_residency_region_reaches_deepgram(region, host):
    deepgram = create_transcriber(
        AppSettings(engine="deepgram", deepgram_region=region),
        secret_store=_AnyKeyStore(),
    )
    assert deepgram._host == host


def test_each_provider_reads_its_own_region_field():
    """Choosing EU for one provider must not move the other one."""
    settings = AppSettings(assemblyai_region="eu", deepgram_region="global")

    assemblyai = create_transcriber(
        replace(settings, engine="assemblyai"), secret_store=_AnyKeyStore()
    )
    deepgram = create_transcriber(
        replace(settings, engine="deepgram"), secret_store=_AnyKeyStore()
    )

    assert assemblyai._region == "eu"
    assert deepgram._host == "api.deepgram.com"


@pytest.mark.parametrize("region", ["eu1", "us1", "au1"])
def test_the_speechmatics_region_and_model_reach_the_provider(region):
    settings = AppSettings(
        engine="speechmatics",
        speechmatics_region=region,
        speechmatics_model="enhanced",
        language_mode="fr",
    )
    built = create_transcriber(settings, secret_store=_AnyKeyStore())

    assert built._base_url == f"https://{region}.asr.api.speechmatics.com/v2"
    assert built._model == "enhanced"
    assert built._language_mode == "fr"


@pytest.mark.parametrize(
    ("region", "host"),
    [
        ("us", "api.soniox.com"),
        ("eu", "api.eu.soniox.com"),
        ("jp", "api.jp.soniox.com"),
        ("in", "api.in.soniox.com"),
    ],
)
def test_the_soniox_region_model_language_and_vocabulary_reach_the_provider(
    region, host
):
    built = create_transcriber(
        AppSettings(
            engine="soniox",
            soniox_region=region,
            language_mode="de",
            custom_vocabulary="Kubernetes, Grafana",
        ),
        secret_store=_AnyKeyStore(),
    )
    assert built._base_url == f"https://{host}/v1"
    assert built._model == "stt-async-v6"
    assert built._language_mode == "de"
    assert built._vocabulary == ["Kubernetes", "Grafana"]


def test_the_meta_model_language_and_vocabulary_reach_the_provider():
    built = create_transcriber(
        AppSettings(
            engine="meta", language_mode="de", custom_vocabulary="Kubernetes, Grafana"
        ),
        secret_store=_AnyKeyStore(),
    )
    assert built._model == "muse-voice-transcribe-1.0"
    assert built._language_mode == "de"
    assert built._keywords == ["Kubernetes", "Grafana"]


def test_the_gemini_model_language_and_vocabulary_reach_the_provider():
    built = create_transcriber(
        AppSettings(
            engine="gemini",
            language_mode="de",
            gemini_model="gemini-4-transcribe",
            custom_vocabulary="Kubernetes, Grafana",
        ),
        secret_store=_AnyKeyStore(),
    )
    assert type(built).__name__ == "GeminiTranscriber"
    assert built._model == "gemini-4-transcribe"
    assert built._language_mode == "de"
    assert built._vocabulary == ["Kubernetes", "Grafana"]


def test_the_openrouter_model_language_and_vocabulary_reach_the_provider():
    built = create_transcriber(
        AppSettings(
            engine="openrouter",
            language_mode="de",
            openrouter_model="mistralai/voxtral-small-transcribe-3-0",
            custom_vocabulary="Kubernetes",
        ),
        secret_store=_AnyKeyStore(),
    )
    assert type(built).__name__ == "OpenRouterTranscriber"
    assert built._model == "mistralai/voxtral-small-transcribe-3-0"
    assert built._language_mode == "de"
    assert built._terms == ["Kubernetes"]
    assert built._base_url == "https://openrouter.ai/api/v1"
    assert built._api_mode == "transcriptions"
    # The custom endpoint's fields never reach it.
    assert built._key_command == ""


def test_openrouter_without_a_key_is_refused_like_every_remote_engine():
    with pytest.raises(TranscriptionError) as raised:
        create_transcriber(AppSettings(engine="openrouter"), secret_store=None)
    assert "key is missing" in str(raised.value)


def test_the_mistral_model_reaches_the_provider():
    built = create_transcriber(
        AppSettings(engine="mistral", language_mode="de"), secret_store=_AnyKeyStore()
    )
    assert built._model == "voxtral-mini-transcribe-3-0"
    assert built._language_mode == "de"
