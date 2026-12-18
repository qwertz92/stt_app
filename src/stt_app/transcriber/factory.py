from __future__ import annotations

from ..config import (
    DEFAULT_AZURE_ENDPOINT,
    DEFAULT_AZURE_SPEECH_MODEL,
    DEFAULT_ELEVENLABS_MODEL,
    DEFAULT_ENGINE,
    DEFAULT_FUNASR_MODEL,
    DEFAULT_LOCAL_ONNX_DEVICE,
    DEFAULT_SILENCE_GATE_THRESHOLD,
    LOCAL_GRANITE_CTC_MODEL_SIZES,
    LOCAL_NEMOTRON_MODEL_SIZES,
    LOCAL_ONNX_ASR_MODEL_SIZES,
    LOCAL_WEBGPU_MODEL_SIZES,
    nemotron_provider_order,
    supports_custom_vocabulary,
)
from ..secret_store import provider_api_key
from ..settings_store import AppSettings, preferred_onnx_device
from .assemblyai_provider import AssemblyAITranscriber
from .azure_provider import AzureLlmSpeechTranscriber
from .base import ITranscriber
from .custom_endpoint_provider import CustomEndpointTranscriber
from .deepgram_provider import DeepgramTranscriber
from .elevenlabs_provider import ElevenLabsTranscriber
from .funasr_provider import FunAsrTranscriber
from .gemini_provider import GeminiTranscriber
from .groq_provider import GroqTranscriber
from .local_faster_whisper import LocalFasterWhisperTranscriber
from .local_nemotron import LocalNemotronTranscriber
from .local_webgpu_asr import LocalOnnxWebGpuTranscriber
from .meta_provider import MetaTranscriber
from .mistral_provider import MistralTranscriber
from .openai_provider import OpenAITranscriber
from .openrouter_provider import OpenRouterTranscriber
from .soniox_provider import SonioxTranscriber
from .speechmatics_provider import SpeechmaticsTranscriber


def _create_local_transcriber(settings: AppSettings) -> ITranscriber:
    """Select the local transcriber for the configured ``model_size``.

    Single source of truth for the onnx-asr → Granite CTC → Nemotron →
    WebGpu → faster-whisper selection, shared by the explicit ``local``
    engine path and the unknown-engine fallback so the two cannot drift.
    """
    if settings.model_size in LOCAL_ONNX_ASR_MODEL_SIZES:
        from .local_onnx_asr import LocalOnnxAsrTranscriber

        return LocalOnnxAsrTranscriber(
            model_size=settings.model_size,
            language_mode=settings.language_mode,
            offline_mode=settings.offline_mode,
            model_dir=settings.model_dir,
        )
    if settings.model_size in LOCAL_GRANITE_CTC_MODEL_SIZES:
        # This graph's CTC head has no prompt or biasing input, so
        # custom_vocabulary does not apply here either.
        from .local_granite_ctc import LocalGraniteCtcTranscriber

        return LocalGraniteCtcTranscriber(
            model_size=settings.model_size,
            language_mode=settings.language_mode,
            offline_mode=settings.offline_mode,
            model_dir=settings.model_dir,
        )
    if settings.model_size in LOCAL_NEMOTRON_MODEL_SIZES:
        # Nemotron's cache-aware ONNX Runtime GenAI streaming has no prompt/
        # biasing input, so custom_vocabulary does not apply here.
        return LocalNemotronTranscriber(
            model_size=settings.model_size,
            language_mode=settings.language_mode,
            offline_mode=settings.offline_mode,
            model_dir=settings.model_dir,
            use_runtime_vad=settings.model_speech_detection_enabled,
            # The ONNX Device setting has to reach this engine too; the picker
            # offers it for Nemotron, and without this the choice was inert.
            provider_order=nemotron_provider_order(
                getattr(settings, "local_onnx_device", DEFAULT_LOCAL_ONNX_DEVICE),
                preferred_onnx_device(settings),
            ),
        )
    if settings.model_size in LOCAL_WEBGPU_MODEL_SIZES:
        # Cohere/Granite ONNX/WebGPU models have no biasing input either.
        return LocalOnnxWebGpuTranscriber(
            model_size=settings.model_size,
            language_mode=settings.language_mode,
            offline_mode=settings.offline_mode,
            model_dir=settings.model_dir,
            device=getattr(settings, "local_onnx_device", DEFAULT_LOCAL_ONNX_DEVICE),
            # Which device `auto` starts with, from a benchmark that measured
            # this model on more than one. Empty for every pinned policy, so
            # the two settings cannot contradict each other.
            preferred_device=preferred_onnx_device(settings),
        )
    return LocalFasterWhisperTranscriber(
        model_size=settings.model_size,
        language_mode=settings.language_mode,
        vad_filter=settings.model_speech_detection_enabled,
        offline_mode=settings.offline_mode,
        model_dir=settings.model_dir,
        custom_vocabulary=getattr(settings, "custom_vocabulary", ""),
    )


def _part_silence_threshold(settings: AppSettings) -> float:
    """The level below which a part of a split remote recording that came
    back empty counts as silent: the silence gate's threshold as the user set
    it, whether or not the gate itself is on."""
    return float(
        getattr(settings, "silence_gate_threshold", DEFAULT_SILENCE_GATE_THRESHOLD)
    )


def create_transcriber(
    settings: AppSettings,
    secret_store=None,
) -> ITranscriber:
    if settings.engine == DEFAULT_ENGINE:
        return _create_local_transcriber(settings)
    if settings.engine == "assemblyai":
        return AssemblyAITranscriber(
            api_key=provider_api_key(secret_store, "assemblyai"),
            language_mode=settings.language_mode,
            model=settings.assemblyai_model,
            custom_vocabulary=getattr(settings, "custom_vocabulary", ""),
            region=getattr(settings, "assemblyai_region", ""),
        )
    if settings.engine == "groq":
        return GroqTranscriber(
            api_key=provider_api_key(secret_store, "groq"),
            language_mode=settings.language_mode,
            model=settings.groq_model,
            custom_vocabulary=getattr(settings, "custom_vocabulary", ""),
            silence_gate_threshold=_part_silence_threshold(settings),
        )
    if settings.engine == "openai":
        return OpenAITranscriber(
            api_key=provider_api_key(secret_store, "openai"),
            language_mode=settings.language_mode,
            model=settings.openai_model,
            custom_vocabulary=getattr(settings, "custom_vocabulary", ""),
            silence_gate_threshold=_part_silence_threshold(settings),
        )
    if settings.engine == "deepgram":
        return DeepgramTranscriber(
            api_key=provider_api_key(secret_store, "deepgram"),
            language_mode=settings.language_mode,
            model=settings.deepgram_model,
            custom_vocabulary=getattr(settings, "custom_vocabulary", ""),
            region=getattr(settings, "deepgram_region", ""),
        )
    if settings.engine == "elevenlabs":
        return ElevenLabsTranscriber(
            api_key=provider_api_key(secret_store, "elevenlabs"),
            language_mode=settings.language_mode,
            model=getattr(settings, "elevenlabs_model", DEFAULT_ELEVENLABS_MODEL),
        )
    if settings.engine == "azure":
        endpoint = getattr(settings, "azure_endpoint", DEFAULT_AZURE_ENDPOINT)
        return AzureLlmSpeechTranscriber(
            api_key=provider_api_key(
                secret_store,
                "azure",
                endpoint=endpoint,
                allow_legacy=settings.allows_legacy_endpoint_key("azure", endpoint),
            ),
            endpoint=endpoint,
            language_mode=settings.language_mode,
            model=getattr(settings, "azure_speech_model", DEFAULT_AZURE_SPEECH_MODEL),
            silence_gate_threshold=_part_silence_threshold(settings),
        )
    if settings.engine == "funasr":
        return FunAsrTranscriber(
            api_key=provider_api_key(secret_store, "funasr"),
            language_mode=settings.language_mode,
            model=getattr(settings, "funasr_model", DEFAULT_FUNASR_MODEL),
        )
    if settings.engine == "custom":
        return CustomEndpointTranscriber(
            api_key=provider_api_key(
                secret_store,
                "custom",
                endpoint=settings.custom_endpoint,
                allow_legacy=settings.allows_legacy_endpoint_key(
                    "custom", settings.custom_endpoint
                ),
            ),
            endpoint=settings.custom_endpoint,
            model=settings.custom_model,
            api_mode=settings.custom_api_mode,
            key_command=settings.custom_key_command,
            language_mode=settings.language_mode,
            custom_vocabulary=getattr(settings, "custom_vocabulary", ""),
            silence_gate_threshold=_part_silence_threshold(settings),
        )
    if settings.engine == "speechmatics":
        # The vocabulary is handed over only to a model with a custom
        # dictionary (not Melia 1), so `supports_custom_vocabulary` answers
        # exactly what the provider receives.
        vocabulary = (
            {"custom_vocabulary": getattr(settings, "custom_vocabulary", "")}
            if supports_custom_vocabulary("speechmatics", settings.speechmatics_model)
            else {}
        )
        return SpeechmaticsTranscriber(
            api_key=provider_api_key(secret_store, "speechmatics"),
            language_mode=settings.language_mode,
            model=settings.speechmatics_model,
            region=settings.speechmatics_region,
            silence_gate_threshold=_part_silence_threshold(settings),
            **vocabulary,
        )
    if settings.engine == "mistral":
        return MistralTranscriber(
            api_key=provider_api_key(secret_store, "mistral"),
            language_mode=settings.language_mode,
            model=settings.mistral_model,
            custom_vocabulary=getattr(settings, "custom_vocabulary", ""),
            silence_gate_threshold=_part_silence_threshold(settings),
        )
    if settings.engine == "openrouter":
        return OpenRouterTranscriber(
            api_key=provider_api_key(secret_store, "openrouter"),
            model=settings.openrouter_model,
            language_mode=settings.language_mode,
            custom_vocabulary=getattr(settings, "custom_vocabulary", ""),
            silence_gate_threshold=_part_silence_threshold(settings),
        )
    if settings.engine == "meta":
        return MetaTranscriber(
            api_key=provider_api_key(secret_store, "meta"),
            language_mode=settings.language_mode,
            model=settings.meta_model,
            custom_vocabulary=getattr(settings, "custom_vocabulary", ""),
            silence_gate_threshold=_part_silence_threshold(settings),
        )
    if settings.engine == "gemini":
        return GeminiTranscriber(
            api_key=provider_api_key(secret_store, "gemini"),
            language_mode=settings.language_mode,
            model=settings.gemini_model,
            custom_vocabulary=getattr(settings, "custom_vocabulary", ""),
            silence_gate_threshold=_part_silence_threshold(settings),
        )
    if settings.engine == "soniox":
        return SonioxTranscriber(
            api_key=provider_api_key(secret_store, "soniox"),
            language_mode=settings.language_mode,
            model=settings.soniox_model,
            region=settings.soniox_region,
            custom_vocabulary=getattr(settings, "custom_vocabulary", ""),
            silence_gate_threshold=_part_silence_threshold(settings),
        )

    # Unknown engine — fall back to local provider.
    return _create_local_transcriber(settings)
